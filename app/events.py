"""GET /api/v1/events?token=<JWT> — SSE (CONTRACT.md 2절).

- 구독자마다 asyncio 큐 하나. 발행 함수는 기다리지 않는다 (수집은 느린 구독자의 영향을 받지 않는다).
- 큐가 넘치면(06-D4) 그 연결만 끊는다. 브라우저의 EventSource 가 자동으로 다시 접속한다.
- 이벤트마다 id 를 붙이고 최근 이벤트를 보관한다. 다시 접속할 때 Last-Event-ID 헤더가 있으면 그 뒤의
  이벤트를 먼저 보낸다 (K9). 경보·상태는 측정값 폭주에 밀려 사라지지 않게 보관함을 따로 둔다.
- 15초마다 ': ping' 주석을 보내 끊긴 연결을 알아챈다.
"""
import asyncio
import json
import logging
from collections import deque
from collections.abc import AsyncIterator

from fastapi import APIRouter, Header, Query
from fastapi.responses import StreamingResponse

import auth

log = logging.getLogger("events")

QUEUE_MAX = 5000          # 구독자별 대기 이벤트 상한 (06-D4: 넘으면 연결을 끊는다)
KEEP_READINGS = 5000      # 다시 접속할 때 보내 줄 최근 측정값 이벤트 수 (K9)
KEEP_OTHERS = 1000        # 최근 경보·상태 이벤트 수
PING_SECONDS = 15.0       # 06-D5

_CLOSE = object()         # 구독자에게 '그만 보내라'고 알리는 표지


class Subscriber:
    def __init__(self) -> None:
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=QUEUE_MAX)
        self.dropped = False


class Broadcaster:
    def __init__(self) -> None:
        self.subscribers: set[Subscriber] = set()
        self._next_id = 1
        self._readings: deque[tuple[int, str]] = deque(maxlen=KEEP_READINGS)
        self._others: deque[tuple[int, str]] = deque(maxlen=KEEP_OTHERS)
        self.closed = False

    # ---- 발행 (이벤트 루프에서 부른다. await 하지 않는다) ----

    def publish(self, event: str, data: dict) -> None:
        eid = self._next_id
        self._next_id += 1
        text = f"id: {eid}\nevent: {event}\ndata: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n"
        (self._readings if event == "reading" else self._others).append((eid, text))
        for sub in list(self.subscribers):
            try:
                sub.queue.put_nowait(text)
            except asyncio.QueueFull:
                self._drop(sub)

    def publish_readings(self, rows: list[dict]) -> None:
        """새로 저장된 측정값 → reading 이벤트 (imu 는 보내지 않는다)."""
        for r in rows:
            if r["type"].lower() == "imu":
                continue
            self.publish("reading", {"device_id": r["device_id"], "seq": r["seq"], "ts": r["ts"],
                                     "data": r["data"]})

    def _drop(self, sub: Subscriber) -> None:
        log.warning("느린 구독자의 연결을 끊는다 (대기 %d건 초과)", QUEUE_MAX)
        sub.dropped = True
        self.subscribers.discard(sub)
        while not sub.queue.empty():
            sub.queue.get_nowait()
        sub.queue.put_nowait(_CLOSE)

    def close(self) -> None:
        """앱을 끝낼 때: 열린 스트림이 종료를 막지 않게 모두 마친다."""
        self.closed = True
        for sub in list(self.subscribers):
            self._drop(sub)

    # ---- 구독 ----

    def subscribe(self, last_id: int | None) -> tuple[Subscriber, list[str]]:
        """구독자를 등록하고, 다시 접속한 경우 놓친 이벤트를 id 순서로 돌려준다.

        등록과 보관함 읽기 사이에 await 가 없어서 같은 이벤트가 두 번 가거나 빠지지 않는다.
        """
        sub = Subscriber()
        if not self.closed:
            self.subscribers.add(sub)
            log.info("SSE 연결, 구독자 %d명%s", len(self.subscribers), " (이어받기)" if last_id is not None else "")
        else:
            sub.queue.put_nowait(_CLOSE)
        missed: list[str] = []
        if last_id is not None:
            merged = sorted([x for x in self._readings if x[0] > last_id] +
                            [x for x in self._others if x[0] > last_id])
            missed = [text for _, text in merged]
        return sub, missed

    def unsubscribe(self, sub: Subscriber) -> None:
        if sub in self.subscribers:
            self.subscribers.discard(sub)
            log.info("SSE 해제, 구독자 %d명", len(self.subscribers))

    async def stream(self, sub: Subscriber, missed: list[str]) -> AsyncIterator[str]:
        try:
            yield ": connected\n\n"      # 헤더와 첫 바이트를 바로 보낸다
            for text in missed:
                yield text
            while True:
                try:
                    item = await asyncio.wait_for(sub.queue.get(), PING_SECONDS)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                if item is _CLOSE:
                    return
                yield item
        finally:
            self.unsubscribe(sub)


broadcaster = Broadcaster()

router = APIRouter(tags=["events"])


def _parse_last_id(value: str | None) -> int | None:
    if value is None:
        return None
    value = value.strip()
    return int(value) if value.isascii() and value.isdigit() else None


@router.get("/events")
async def events(token: str | None = Query(None),
                 last_event_id: str | None = Header(None, alias="Last-Event-ID")) -> StreamingResponse:
    # 스트림을 시작하기 전에 검증한다. EventSource 는 헤더를 못 붙이므로 ?token= 으로만 인증한다.
    if not token:
        raise auth._unauthorized("authentication required")
    # 로그인 토큰(계약 ?token=<JWT>, 채점기가 쓴다)과 SSE 전용 토큰(대시보드가 쓴다) 둘 다 받는다
    auth.decode_token(token, (auth.AUDIENCE, auth.SSE_AUDIENCE))
    sub, missed = broadcaster.subscribe(_parse_last_id(last_event_id))
    return StreamingResponse(
        broadcaster.stream(sub, missed), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
