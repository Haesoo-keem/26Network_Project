"""앱 생성, 라우터 등록, 수집 작업 시작·종료, 정적 화면."""
import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, FastAPI
from fastapi.staticfiles import StaticFiles

import alerts
import auth
import readings
import status
from config import settings
from db import get_db

STATIC_DIR = Path(__file__).parent / "static"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")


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
    if settings.mqtt_prefix:
        import ingest as ingest_module
        from ingest import Ingest
        ingest_module.on_new_readings.append(lambda _rows: tracker.poke())
        ingest_module.on_status.append(lambda _msg: tracker.poke())
        ingest_module.on_new_readings_async.append(engine.on_readings)
        ingest = Ingest(db, settings.mqtt_host, settings.mqtt_port, settings.mqtt_prefix,
                        settings.mqtt_user, settings.mqtt_pw)
        await ingest.start()
    else:
        log.warning("MQTT_PREFIX 가 비어 있어 수집을 시작하지 않는다")
    yield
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
app.include_router(api)

# 정적 화면은 API 라우터를 모두 등록한 뒤 마지막에 붙인다
app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
