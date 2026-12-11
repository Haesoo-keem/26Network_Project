"""앱 생성, 라우터 등록, 수집 작업 시작·종료, 정적 화면."""
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, FastAPI
from fastapi.staticfiles import StaticFiles

import auth
import readings
from config import settings
from db import get_db

STATIC_DIR = Path(__file__).parent / "static"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")


@asynccontextmanager
async def lifespan(app: FastAPI):
    db = get_db()
    ingest = None
    if settings.mqtt_prefix:
        from ingest import Ingest
        ingest = Ingest(db, settings.mqtt_host, settings.mqtt_port, settings.mqtt_prefix,
                        settings.mqtt_user, settings.mqtt_pw)
        await ingest.start()
    else:
        log.warning("MQTT_PREFIX 가 비어 있어 수집을 시작하지 않는다")
    yield
    if ingest:
        await ingest.stop()


app = FastAPI(title="스마트 캠퍼스 IoT 서비스", lifespan=lifespan)

api = APIRouter(prefix="/api/v1")


@api.get("/health")
def health() -> dict:
    return {"status": "ok"}


api.include_router(auth.router)
api.include_router(readings.router)
app.include_router(api)

# 정적 화면은 API 라우터를 모두 등록한 뒤 마지막에 붙인다
app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
