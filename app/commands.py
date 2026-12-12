"""환기장치 제어: POST /api/v1/devices/{device_id}/commands (CONTRACT.md 2절, manager 만).

결과 (08-D1):
  acked            ACK_WAIT_SECONDS 안에 ack(result ok) 가 왔다
  state_confirmed  ack 는 없었지만 명령 발행 이후에 받은 측정값의 state 가 요청과 같다
  failed           둘 다 아니거나, ack 가 rejected 이거나(08-D5), 발행하지 못했다

재전송은 하지 않는다 (08-D2). 같은 Idempotency-Key 는 10분 동안 처음 응답을 그대로 돌려주고
다시 발행하지 않는다 (08-D3 · D4). 발행 전에 DB 에 적어 두므로, 기다리는 중에 앱이 죽었어도
다시 발행하지 않고 같은 cmd_id 로 failed 를 돌려준다 (08-D7).
"""
import asyncio
import json
import logging
import time
import uuid
from collections.abc import Callable

from fastapi import APIRouter, Body, Depends, Header, HTTPException

import auth
from db import Database, get_db

log = logging.getLogger("commands")

ACK_WAIT_SECONDS = 13.5           # 요청을 받은 때부터. 계약의 15초까지 1.5초 여유
IDEMPOTENCY_MS = 10 * 60 * 1000   # 계약: 10분
ACTIONS = ("on", "off")


def now_ms() -> int:
    return time.time_ns() // 1_000_000


class CommandService:
    def __init__(self, db: Database, publish: Callable[[str, bytes], bool], prefix: str,
                 wait_seconds: float = ACK_WAIT_SECONDS):
        self.db = db
        self.publish = publish          # (topic, payload) → 보냈으면 True
        self.prefix = prefix
        self.wait_seconds = wait_seconds
        # cmd_id → (device_id, ack 를 받을 future)
        self.pending: dict[str, tuple[str, asyncio.Future]] = {}
        # Idempotency-Key → 처리 중인 작업
        self.inflight: dict[str, asyncio.Task] = {}
        self._tasks: set[asyncio.Task] = set()

    def on_ack(self, device_id: str, payload: bytes, received_at: int) -> None:
        """수집 작업이 ack 토픽의 메시지를 넘긴다 (이벤트 루프). ack 의 ts 는 쓰지 않는다."""
        try:
            ack = json.loads(payload)
            cmd_id, result = ack["cmd_id"], ack["result"]
        except (ValueError, KeyError, TypeError):
            log.warning("해석할 수 없는 ack 무시: %s", device_id)
            return
        entry = self.pending.get(cmd_id) if isinstance(cmd_id, str) else None
        if entry is None or entry[0] != device_id or result not in ("ok", "rejected"):
            return
        future = entry[1]
        if not future.done():   # duplicate: true 로 또 와도 처음 것만 쓴다
            future.set_result(ack)

    async def submit(self, device: dict, action: str, user: str, key: str | None) -> dict:
        deadline = time.monotonic() + self.wait_seconds
        if key is None:
            return await self._shielded(self._start(self._execute(device, action, user, None, deadline)))
        # 확인과 등록 사이에 await 가 없어서, 같은 키가 동시에 와도 작업은 하나만 생긴다
        task = self.inflight.get(key)
        if task is None:
            task = self._start(self._resolve(device, action, user, key, deadline))
            self.inflight[key] = task
            task.add_done_callback(lambda _t: self.inflight.pop(key, None))
        return await self._shielded(task)

    def _start(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    @staticmethod
    async def _shielded(task: asyncio.Task) -> dict:
        # 클라이언트가 연결을 끊어도 명령 처리와 결과 기록은 끝까지 한다
        return await asyncio.shield(task)

    async def _resolve(self, device: dict, action: str, user: str, key: str, deadline: float) -> dict:
        row = await asyncio.to_thread(self.db.command_by_key, key, now_ms() - IDEMPOTENCY_MS)
        if row is None:
            return await self._execute(device, action, user, key, deadline)
        if row["result"] is not None:
            return {"cmd_id": row["cmd_id"], "result": row["result"], "state": row["state"]}
        # 결과가 없는데 처리 중인 작업도 없다 = 앞의 앱이 기다리던 중에 끝났다
        state = await self._last_state(row["device_id"])
        return await self._finish(row["cmd_id"], "failed", state)

    async def _execute(self, device: dict, action: str, user: str, key: str | None, deadline: float) -> dict:
        device_id, cmd_id = device["device_id"], f"c-{uuid.uuid4().hex[:12]}"
        await asyncio.to_thread(self.db.add_command, cmd_id, device_id, action, user, key, now_ms())
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self.pending[cmd_id] = (device_id, future)   # 발행 전에 등록해야 빠른 ack 를 놓치지 않는다
        try:
            topic = f"{self.prefix}/{device['room']}/vent/{device_id}/cmd"
            payload = json.dumps({"cmd_id": cmd_id, "action": action}).encode()
            published_at = now_ms()
            if not self.publish(topic, payload):
                log.warning("명령 발행 실패: %s %s", device_id, cmd_id)
                return await self._finish(cmd_id, "failed", await self._last_state(device_id))
            try:
                ack = await asyncio.wait_for(future, max(0.0, deadline - time.monotonic()))
            except asyncio.TimeoutError:
                ack = None
        finally:
            self.pending.pop(cmd_id, None)

        if ack is not None:
            state = ack.get("state")
            if state not in ACTIONS:
                state = await self._last_state(device_id)
            return await self._finish(cmd_id, "acked" if ack["result"] == "ok" else "failed", state)
        # 발행 전에 받은 값은 쓰지 않는다. 이미 on 인 vent 가 멈춘 경우를 확인으로 세지 않기 위해서다
        if await self._last_state(device_id, since=published_at) == action:
            return await self._finish(cmd_id, "state_confirmed", action)
        return await self._finish(cmd_id, "failed", await self._last_state(device_id))

    async def _last_state(self, device_id: str, since: int | None = None) -> str | None:
        """마지막으로 받은 측정값의 state. 없으면 None (08-D8)."""
        state = await asyncio.to_thread(self.db.last_state, device_id, since)
        return state if state in ACTIONS else None

    async def _finish(self, cmd_id: str, result: str, state: str | None) -> dict:
        await asyncio.to_thread(self.db.finish_command, cmd_id, result, state, now_ms())
        log.info("명령 %s: %s (state=%s)", cmd_id, result, state)
        return {"cmd_id": cmd_id, "result": result, "state": state}


# lifespan 에서 만든다
service: CommandService | None = None

router = APIRouter(tags=["commands"])


@router.post("/devices/{device_id}/commands")
async def send_command(
    device_id: str,
    body: dict = Body(...),
    idempotency_key: str | None = Header(None),
    user: dict = Depends(auth.require_manager),
) -> dict:
    # 검사 순서: 인증(401) → 역할(403) → 기기(404) → vent(422) → action(422)
    device = await asyncio.to_thread(get_db().device, device_id)
    if device is None:
        raise HTTPException(404, "device not found")
    if device["type"].lower() != "vent":
        raise HTTPException(422, "device does not accept commands")
    action = body.get("action")
    if action not in ACTIONS:
        raise HTTPException(422, "action must be 'on' or 'off'")
    if service is None:
        raise HTTPException(503, "command service is not ready")
    return await service.submit(device, action, user["sub"], idempotency_key or None)
