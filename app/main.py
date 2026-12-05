"""앱 생성, 라우터 등록, 정적 화면."""
from pathlib import Path

from fastapi import APIRouter, FastAPI
from fastapi.staticfiles import StaticFiles

import auth

STATIC_DIR = Path(__file__).parent / "static"

app = FastAPI(title="스마트 캠퍼스 IoT 서비스")

api = APIRouter(prefix="/api/v1")


@api.get("/health")
def health() -> dict:
    return {"status": "ok"}


api.include_router(auth.router)
app.include_router(api)

# 정적 화면은 API 라우터를 모두 등록한 뒤 마지막에 붙인다
app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
