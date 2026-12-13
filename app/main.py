"""앱 생성, 라우터 등록, 수집 작업 시작·종료, 정적 화면."""
import asyncio
import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, FastAPI
from fastapi.staticfiles import StaticFiles

import alerts
import auth
import commands
import events
import info
import readings
import status
from config import settings
from db import get_db

STATIC_DIR = Path(__file__).parent / "static"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")

_TOKEN_IN_URL = re.compile(r"(token=)[^&\s\"]*")


class HideTokenFilter(logging.Filter):
    """접근 로그에 남는 요청 주소의 token= 값을 가린다 (K6: SSE 는 쿼리로만 인증한다)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(_TOKEN_IN_URL.sub(r"\1***", a) if isinstance(a, str) else a for a in record.args)
        if isinstance(record.msg, str):
            record.msg = _TOKEN_IN_URL.sub(r"\1***", record.msg)
        return True


logging.getLogger("uvicorn.access").addFilter(HideTokenFilter())


@asynccontextmanager
async def lifespan(app: FastAPI):
    db = get_db()
    ingest = None
    # 04: 상태 추적. 측정값·status 가 올 때 바로, 아니면 1초마다 다시 계산한다
    tracker = status.StatusTracker(db)
    tracker_task = asyncio.create_task(tracker.run(), name="status")
    # 05: 경보. 구간 상태는 DB 에서 복원하고, door 120초는 1초 주기로 검사한다
    engine = alerts.AlertEngine(db)
    engine_task = asyncio.create_task(engine.run(), name="alerts")
    status.on_change.append(lambda e: events.broadcaster.publish("status", e))
    alerts.on_new_alert.append(lambda a: events.broadcaster.publish("alert", a))
    if settings.mqtt_prefix:
        import ingest as ingest_module
        from ingest import Ingest
        ingest_module.on_new_readings.append(lambda _rows: tracker.poke())
        ingest_module.on_status.append(lambda _msg: tracker.poke())
        ingest_module.on_new_readings_async.append(engine.on_readings)
        ingest_module.on_new_readings.append(events.broadcaster.publish_readings)
        ingest = Ingest(db, settings.mqtt_host, settings.mqtt_port, settings.mqtt_prefix,
                        settings.mqtt_user, settings.mqtt_pw)
        commands.service = commands.CommandService(db, ingest.publish, settings.mqtt_prefix)
        ingest_module.on_ack.append(commands.service.on_ack)
        await ingest.start()
    else:
        log.warning("MQTT_PREFIX 가 비어 있어 수집을 시작하지 않는다")
    yield
    events.broadcaster.close()   # 열린 SSE 스트림이 종료를 막지 않게
    if ingest:
        await ingest.stop()
    for t in (tracker_task, engine_task):
        t.cancel()
    await asyncio.gather(tracker_task, engine_task, return_exceptions=True)


app = FastAPI(title="스마트 캠퍼스 IoT 서비스", lifespan=lifespan)

api = APIRouter(prefix="/api/v1")


@api.get("/health")
def health() -> dict:
    return {"status": "ok"}


api.include_router(auth.router)
api.include_router(readings.router)
api.include_router(status.router)
api.include_router(alerts.router)
api.include_router(events.router)
api.include_router(commands.router)
api.include_router(info.router)
app.include_router(api)

# 정적 화면은 API 라우터를 모두 등록한 뒤 마지막에 붙인다
app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
