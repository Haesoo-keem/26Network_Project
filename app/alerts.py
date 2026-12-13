"""경보 엔진 (05) · GET /api/v1/alerts (CONTRACT.md 5절).

구간(episode): 조건을 만족하는 메시지에서 시작하고 만족하지 않는 첫 메시지에서 끝난다.
끝난 뒤 60초 안에(60초 이하) 다시 만족하면 같은 구간으로 이어 보고 경보를 또 내지 않는다.
경보 1건 = 구간 1개. 시각은 모두 서버 수신 시각(received_at, epoch ms)이다.

door_open_long 은 구간이 아니라 '열린 상태'에서 시작한다. open 이 된 뒤 closed 없이 120초가
지난 시점이 구간 시작이라, 메시지가 없어도 1초 주기 검사가 경보를 만든다.
"""
import asyncio
import logging
import math
import time
from collections.abc import Callable

from fastapi import APIRouter, Depends, Query

import auth
from db import Database, get_db
from validation import INT64_MAX, INT64_MIN

log = logging.getLogger("alerts")

# 임계값은 한 곳에만 둔다 (바꾸지 않는다: 계약 5절)
TEMPERATURE_MIN = 30.0
CO2_MIN = 2500
POWER_MIN = 600
FALL_MIN = 2.5
DOOR_OPEN_MS = 120_000
MERGE_GAP_MS = 60_000
CHECK_SECONDS = 1.0
# 앱을 켠 직후에는 door 검사를 미룬다: 브로커가 보관한 closed 를 먼저 반영해야 오경보가 없다
STARTUP_GRACE_SECONDS = 5.0

ALERT_OF_KIND = {"env": "overheat", "co2": "co2_high", "power": "overload",
                 "occupancy": "over_capacity", "door": "door_open_long", "imu": "fall"}

# 새 경보가 저장될 때마다 경보 dict 를 받는 함수들 (06 의 SSE 가 붙는다)
on_new_alert: list[Callable[[dict], None]] = []


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def _accel(sample) -> float:
    return math.sqrt(sample[0] ** 2 + sample[1] ** 2 + sample[2] ** 2)


def condition(kind: str, data: dict) -> str | None:
    """메시지 하나가 경보 조건을 만족하면 설명 문자열을, 아니면 None 을 돌려준다 (door 제외)."""
    try:
        if kind == "env":
            v = data["temperature"]
            return f"온도 {v}°C" if v >= TEMPERATURE_MIN else None
        if kind == "co2":
            v = data["co2"]
            return f"CO2 {v}ppm" if v >= CO2_MIN else None
        if kind == "power":
            v = data["power"]
            return f"전력 {v}W" if v >= POWER_MIN else None
        if kind == "occupancy":
            c, cap = data["count"], data["capacity"]
            return f"인원 {c}명 / 정원 {cap}명" if c > cap else None
        if kind == "imu":
            g = max(_accel(s) for s in data["samples"])
            return f"낙상 감지 (가속도 {g:.2f}g)" if g >= FALL_MIN else None
    except (KeyError, TypeError, IndexError, ValueError):
        return None
    return None


class AlertEngine:
    """구간 상태 머신. handle · tick 은 시간을 인자로 받아 DB 없이도 시험할 수 있다."""

    def __init__(self, db: Database | None = None):
        self.db = db
        self.state: dict[str, dict] = {}
        # 이 시각 전에 지난 door 120초는 closed 를 받았을 때 경보하지 않는다 (run 에서 정한다)
        self.ready_ms = 0
        if db is not None:
            for st in db.alert_states():
                self.state[st["device_id"]] = st
        self._lock = asyncio.Lock()

    def _st(self, device_id: str) -> dict:
        return self.state.setdefault(device_id, {"device_id": device_id, "active": False, "end_ms": None,
                                                  "door_open_at": None, "door_alerted": False})

    def handle(self, readings: list[dict]) -> tuple[list[dict], list[dict]]:
        """새로 저장된 측정값(도착 순서) → (새 경보 목록, 바뀐 구간 상태 목록)."""
        alerts: list[dict] = []
        dirty: dict[str, dict] = {}
        for r in readings:
            kind, did, t = r["type"].lower(), r["device_id"], r["received_at"]
            if kind not in ALERT_OF_KIND:
                continue
            st = self._st(did)
            before = dict(st)
            if kind == "door":
                late = self._door(st, r["data"].get("state"), t)
                if late is not None:
                    alerts.append(late)
            else:
                msg = condition(kind, r["data"])
                if msg is not None:
                    if not st["active"]:
                        ended = st["end_ms"]
                        st["active"] = True
                        if ended is None or t - ended > MERGE_GAP_MS:  # 60초 이하면 같은 구간
                            alerts.append({"type": ALERT_OF_KIND[kind], "device_id": did,
                                           "started_at": t, "created_at": now_ms(), "message": msg})
                        st["end_ms"] = None
                elif st["active"]:
                    st["active"] = False
                    st["end_ms"] = t  # 구간의 끝 = 만족하지 않는 첫 메시지의 수신 시각
            if st != before:
                dirty[did] = dict(st)
        return alerts, list(dirty.values())

    def _door(self, st: dict, state: str | None, t: int) -> dict | None:
        """door 상태를 반영한다. 닫힘을 받고서야 낼 경보가 있으면 돌려준다."""
        alert = None
        if state == "open":
            if st["door_open_at"] is None:  # open 이 반복돼도 시작 시각을 밀지 않는다
                st["door_open_at"], st["door_alerted"] = t, False
        elif state == "closed":
            at = st["door_open_at"]
            # 120초를 넘긴 뒤 1초 주기 검사가 돌기 전에 closed 가 온 경우.
            # 앱이 꺼진 동안 지난 120초는 제외한다: 밀린 closed 는 실제보다 늦게 받은 것처럼 보인다
            if (at is not None and not st["door_alerted"] and t - at >= DOOR_OPEN_MS
                    and at + DOOR_OPEN_MS >= self.ready_ms):
                alert = self._door_alert(st["device_id"], at, now_ms())
            st["door_open_at"], st["door_alerted"] = None, False
        return alert

    @staticmethod
    def _door_alert(device_id: str, open_at: int, now: int) -> dict:
        return {"type": "door_open_long", "device_id": device_id, "started_at": open_at + DOOR_OPEN_MS,
                "created_at": now, "message": f"문이 {DOOR_OPEN_MS // 1000}초 넘게 열려 있음"}

    def tick(self, now: int) -> tuple[list[dict], list[dict]]:
        """열린 지 120초가 지난 door 의 경보를 만든다 (메시지가 없어도)."""
        alerts, dirty = [], []
        for did, st in self.state.items():
            at = st["door_open_at"]
            if at is not None and not st["door_alerted"] and now - at >= DOOR_OPEN_MS:
                st["door_alerted"] = True
                alerts.append(self._door_alert(did, at, now))
                dirty.append(dict(st))
        return alerts, dirty

    # ---- 저장과 알림 ----

    async def _persist(self, alerts: list[dict], dirty: list[dict]) -> None:
        if not alerts and not dirty:
            return
        saved = await asyncio.to_thread(self.db.save_alerts, alerts, dirty)
        for a in saved:
            log.info("경보 %s %s %s", a["alert_id"], a["type"], a["device_id"])
            for fn in on_new_alert:
                try:
                    fn(a)
                except Exception:
                    log.exception("경보 후속 처리 실패")

    async def on_readings(self, readings: list[dict]) -> None:
        """수집 파이프라인이 저장 직후 순서대로 부른다."""
        async with self._lock:
            alerts, dirty = self.handle(readings)
            await self._persist(alerts, dirty)

    async def run(self) -> None:
        self.ready_ms = now_ms() + int(STARTUP_GRACE_SECONDS * 1000)
        await asyncio.sleep(STARTUP_GRACE_SECONDS)
        while True:
            await asyncio.sleep(CHECK_SECONDS)
            try:
                async with self._lock:
                    alerts, dirty = self.tick(now_ms())
                    await self._persist(alerts, dirty)
            except Exception:
                log.exception("door 경보 검사 실패")


router = APIRouter(tags=["alerts"])


@router.get("/alerts", dependencies=[Depends(auth.current_user)])
def list_alerts(frm: int | None = Query(None, alias="from", ge=INT64_MIN, le=INT64_MAX),
                to: int | None = Query(None, ge=INT64_MIN, le=INT64_MAX)) -> dict:
    return {"items": get_db().alerts(frm, to)}
