"""MQTT 수신 → 검증 → 묶음 쓰기 → 새 측정값 알림.

- paho 콜백(별도 스레드)은 서버 수신 시각만 찍고 asyncio 큐로 넘긴다. DB 작업은 하지 않는다.
- 소비 작업은 최대 BATCH_SECONDS 또는 BATCH_SIZE 건씩 묶어 쓴다 (03-D2).
- 새로 저장된 측정값만 on_new_readings 의 함수들로 넘긴다 (상태 · 경보 · SSE 가 붙는다).
"""
import asyncio
import logging
import time
from collections import Counter
from collections.abc import Awaitable, Callable

import paho.mqtt.client as mqtt

from db import RETENTION_MS, Database
from validation import Invalid, parse_topic, validate_reading

log = logging.getLogger("ingest")

# 지속 세션의 이름. 재시작해도 같아야 브로커가 보관한 메시지를 이어 받는다 (같은 이름이 둘이면 서로 끊는다)
CLIENT_ID = "app-bridge"
BATCH_SECONDS = 0.2
BATCH_SIZE = 100
STATS_SECONDS = 30
RETENTION_CHECK_SECONDS = 10 * 60

# 새로 저장된 측정값 목록을 받는 함수들 (이벤트 루프에서 부른다)
on_new_readings: list[Callable[[list[dict]], None]] = []
# 같은 목록을 받지만 저장 직후 순서대로 await 한다 (05 경보: DB 쓰기가 이벤트 루프를 막지 않게)
on_new_readings_async: list[Callable[[list[dict]], Awaitable[None]]] = []
# 연결 상태 메시지를 받는 함수들 (04)
on_status: list[Callable[[dict], None]] = []
# 환기장치 ack 를 받는 함수들 (08). 인자: (device_id, payload bytes, received_at)
on_ack: list[Callable[[str, bytes, int], None]] = []

stats: Counter = Counter()


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def subscriptions(prefix: str) -> list[tuple[str, int]]:
    # 안내서 3.3: prefix 는 그대로 적고 뒤는 와일드카드. 방 이름은 받은 토픽에서 읽는다.
    return [
        (f"{prefix}/+/+/+", 1),
        (f"{prefix}/+/+/+/status", 1),
        (f"{prefix}/+/vent/+/ack", 1),
    ]


class Pipeline:
    """큐에 들어온 원시 메시지를 분류·검증하고 묶어서 쓴다. MQTT 없이도 시험할 수 있다."""

    def __init__(self, db: Database, prefix: str):
        self.db = db
        self.prefix = prefix
        self.queue: asyncio.Queue[tuple[str, bytes, int]] = asyncio.Queue()

    def classify(self, topic_str: str, payload: bytes, received_at: int,
                 readings: list[dict], statuses: list[dict]) -> None:
        stats["received"] += 1
        topic = parse_topic(topic_str, self.prefix)
        if topic is None:
            stats["rejected:bad_topic"] += 1
            return
        if topic.tail is None:
            try:
                r = validate_reading(topic, payload)
            except Invalid as e:
                stats[f"rejected:{e.reason}"] += 1
                return
            readings.append({"device_id": r.device_id, "type": r.kind, "room": r.room,
                             "seq": r.seq, "ts": r.ts, "received_at": received_at, "data": r.data})
        elif topic.tail == "status":
            text = payload.decode("utf-8", "replace").strip()
            if text not in ("online", "offline"):
                stats["rejected:bad_status"] += 1
                return
            statuses.append({"device_id": topic.device_id, "type": topic.kind, "room": topic.room,
                             "status": text, "received_at": received_at})
        elif topic.tail == "ack":
            stats["acks"] += 1
            for fn in on_ack:
                _safe(fn, topic.device_id, payload, received_at)
        # cmd 는 앱이 보낸 것이라 무시한다

    async def run(self) -> None:
        """큐를 계속 비운다. 한 묶음의 오류가 작업을 끝내지 않는다."""
        while True:
            first = await self.queue.get()
            batch = [first]
            deadline = time.monotonic() + BATCH_SECONDS
            while len(batch) < BATCH_SIZE:
                timeout = deadline - time.monotonic()
                if timeout <= 0:
                    break
                try:
                    batch.append(await asyncio.wait_for(self.queue.get(), timeout))
                except asyncio.TimeoutError:
                    break
            try:
                await self.process(batch)
            except Exception:
                stats["batch_errors"] += 1
                log.exception("묶음 처리 실패 (%d건)", len(batch))

    async def process(self, batch: list[tuple[str, bytes, int]]) -> list[dict]:
        readings: list[dict] = []
        statuses: list[dict] = []
        for topic, payload, received_at in batch:
            try:
                self.classify(topic, payload, received_at, readings, statuses)
            except Exception:
                stats["rejected:error"] += 1
                log.exception("메시지 처리 실패: %s", topic)
        if not readings and not statuses:
            return []
        stored = await asyncio.to_thread(self.db.write_batch, readings, statuses)
        stats["stored"] += len(stored)
        stats["duplicate"] += len(readings) - len(stored)
        if stored:
            for fn in on_new_readings:
                _safe(fn, stored)
            for afn in on_new_readings_async:
                try:
                    await afn(stored)
                except Exception:
                    log.exception("후속 처리 실패: %s", getattr(afn, "__name__", afn))
        for s in statuses:
            for fn in on_status:
                _safe(fn, s)
        return stored


def _safe(fn, *args) -> None:
    try:
        fn(*args)
    except Exception:
        log.exception("후속 처리 실패: %s", getattr(fn, "__name__", fn))


class Ingest:
    """브로커 연결과 소비 · 통계 · 보관 작업을 묶는다."""

    def __init__(self, db: Database, host: str, port: int, prefix: str, user: str, password: str):
        self.pipeline = Pipeline(db, prefix)
        self.db = db
        self.host, self.port, self.prefix = host, port, prefix
        self.loop: asyncio.AbstractEventLoop | None = None
        self.tasks: list[asyncio.Task] = []
        self.client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=CLIENT_ID,
            # 앱이 꺼진 사이의 QoS 1 메시지(door · vent · status · ack)를 브로커가 보관했다가 준다.
            # door 는 이벤트 때만 보내서, 놓친 closed 는 다시 오지 않는다
            clean_session=False,
        )
        self.client.username_pw_set(user, password)
        self.client.reconnect_delay_set(min_delay=1, max_delay=5)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message
        self.client.on_subscribe = self._on_subscribe

    async def start(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.tasks = [
            asyncio.create_task(self.pipeline.run(), name="ingest"),
            asyncio.create_task(self._log_stats(), name="ingest-stats"),
            asyncio.create_task(self._retention(), name="retention"),
        ]
        # 브로커가 늦게 떠도 loop_start 의 스레드가 계속 다시 붙는다
        self.client.connect_async(self.host, self.port, keepalive=30)
        self.client.loop_start()

    async def stop(self) -> None:
        self.client.disconnect()
        self.client.loop_stop()
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    def publish(self, topic: str, payload: bytes) -> bool:
        """명령 발행 (08). QoS 1, retain 없음(08-D9). 브로커에 연결돼 있지 않으면 False."""
        if not self.client.is_connected():
            return False   # 쌓아 두었다가 나중에 보내지 않는다
        return self.client.publish(topic, payload, qos=1, retain=False).rc == mqtt.MQTT_ERR_SUCCESS

    # ---- paho 콜백 (paho 스레드) ----

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            log.warning("브로커 연결 거부: %s", reason_code)
            return
        # 다시 연결될 때마다 구독한다 (안내서 10: 구독은 on_connect 안에서)
        client.subscribe(subscriptions(self.prefix))
        log.info("브로커 연결, 구독: %s/...", self.prefix)

    def _on_subscribe(self, client, userdata, mid, reason_codes, properties):
        # ACL 등으로 거부된 구독은 SUBACK 의 실패 코드로만 알 수 있다
        for code in reason_codes:
            if code.is_failure:
                log.warning("브로커 구독 거부: %s", code)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties):
        log.warning("브로커 연결 끊김: %s (자동 재접속)", reason_code)

    def _on_message(self, client, userdata, message):
        received_at = now_ms()  # 서버가 받은 시각 = 시간 판정의 기준
        self.loop.call_soon_threadsafe(
            self.pipeline.queue.put_nowait, (message.topic, bytes(message.payload), received_at))

    # ---- 주기 작업 ----

    async def _log_stats(self) -> None:
        last: dict = {}
        while True:
            await asyncio.sleep(STATS_SECONDS)
            current = dict(stats)
            if current != last:
                log.info("수집 통계 %s, 대기 %d건", current, self.pipeline.queue.qsize())
                last = current

    async def _retention(self) -> None:
        while True:
            try:
                n = await asyncio.to_thread(self.db.delete_older_than, now_ms() - RETENTION_MS)
                if n:
                    log.info("24시간 지난 측정값 %d건 삭제", n)
            except Exception:
                log.exception("보관 기간 정리 실패")
            await asyncio.sleep(RETENTION_CHECK_SECONDS)
