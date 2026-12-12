"""기기 상태 판정 (04) · GET /api/v1/devices (CONTRACT.md 3절).

판정 규칙 (위에서부터 먼저 적용):
  offline  마지막 status 메시지가 offline
  stale    마지막 측정값을 받은 지 STALE_MS 초과 (vent 90초, door 는 판정 안 함)
  online   그 밖. status 를 못 받았어도 데이터가 오면 online

시간은 모두 서버가 받은 시각(received_at, epoch ms)이다. 메시지의 ts 는 쓰지 않는다.
"""
import asyncio
import logging
import time
from collections.abc import Callable

from fastapi import APIRouter, Depends

import auth
from db import Database, get_db

log = logging.getLogger("status")

# 임계값은 한 곳에만 둔다 (바꾸지 않는다: 학생용 20)
STALE_MS_DEFAULT = 30_000
STALE_MS_BY_KIND: dict[str, int | None] = {
    "vent": 90_000,
    "door": None,  # 이벤트형이라 stale 판정 대상이 아니다 (offline 은 적용)
}
CHECK_SECONDS = 1.0  # 04-D1

# 상태가 바뀔 때마다 {"device_id", "status"} 를 받는 함수들 (06 의 SSE 가 붙는다)
on_change: list[Callable[[dict], None]] = []

# 앱이 시작된 시각. 시작 직후 공백을 기기 장애로 표시하지 않는 데 쓴다 (04-D3).
_started_at: int = time.time_ns() // 1_000_000


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def stale_ms(kind: str) -> int | None:
    return STALE_MS_BY_KIND.get(kind.lower(), STALE_MS_DEFAULT)


def derive(status: str | None, last_seen: int | None, status_at: int | None,
           kind: str, now: int, started_at: int = 0) -> str:
    """(마지막 status, 마지막 데이터 수신, 종류, 현재 시각) → online | stale | offline."""
    if status == "offline":
        return "offline"
    limit = stale_ms(kind)
    if limit is None:
        return "online"
    # 데이터가 한 번도 없으면 status 를 받은 시각부터 센다.
    ref = last_seen if last_seen is not None else status_at
    # 04-D3: 앱이 켜지기 전의 공백은 세지 않는다 → 시작 후 limit 동안은 stale 이 되지 않는다
    ref = max(ref if ref is not None else started_at, started_at)
    return "stale" if now - ref > limit else "online"


def snapshot(db: Database, now: int | None = None, started_at: int | None = None) -> list[dict]:
    """모든 기기의 현재 상태 (/devices 응답 형식)."""
    now = now_ms() if now is None else now
    started_at = _started_at if started_at is None else started_at
    return [
        {"device_id": d["device_id"], "type": d["type"], "room": d["room"],
         "status": derive(d["status"], d["last_seen"], d["status_at"], d["type"], now, started_at),
         "last_seen": d["last_seen"]}
        for d in db.devices()
    ]


class StatusTracker:
    """주기적으로(그리고 메시지가 올 때) 상태를 다시 계산해 바뀐 것만 알린다."""

    def __init__(self, db: Database, check_seconds: float = CHECK_SECONDS):
        self.db = db
        self.check_seconds = check_seconds
        self.current: dict[str, str] = {}
        self._wake = asyncio.Event()

    def poke(self) -> None:
        """데이터·status 를 받았을 때 바로 다시 계산하게 한다 (이벤트 루프에서 부른다)."""
        self._wake.set()

    def refresh(self, now: int | None = None) -> list[dict]:
        """상태를 다시 계산하고 바뀐 기기의 이벤트 목록을 돌려준다 (동기 함수)."""
        events = []
        for d in snapshot(self.db, now):
            if self.current.get(d["device_id"]) != d["status"]:
                self.current[d["device_id"]] = d["status"]
                events.append({"device_id": d["device_id"], "status": d["status"]})
        return events

    async def run(self) -> None:
        while True:
            try:
                events = await asyncio.to_thread(self.refresh)
                for e in events:
                    log.info("상태 변경: %s → %s", e["device_id"], e["status"])
                    for fn in on_change:
                        try:
                            fn(e)
                        except Exception:
                            log.exception("상태 변경 후속 처리 실패")
            except Exception:
                log.exception("상태 계산 실패")
            try:
                await asyncio.wait_for(self._wake.wait(), self.check_seconds)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()


router = APIRouter(tags=["devices"])


@router.get("/devices", dependencies=[Depends(auth.current_user)])
def list_devices() -> list[dict]:
    return snapshot(get_db())
