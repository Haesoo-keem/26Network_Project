"""GET /api/v1/info — 대시보드가 화면에 표시할 식별값 (10-D4, 계약 밖 추가 API).

화면 코드에 prefix·학번을 적지 않고 환경 변수에서 온 값을 알려 준다.
"""
from fastapi import APIRouter, Depends

import auth
from config import settings

router = APIRouter(tags=["info"])


@router.get("/info", dependencies=[Depends(auth.current_user)])
def info() -> dict:
    return {"prefix": settings.mqtt_prefix, "student_id": settings.student_id}
