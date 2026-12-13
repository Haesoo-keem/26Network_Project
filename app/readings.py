"""GET /api/v1/readings (CONTRACT.md 2절)."""
import re

from fastapi import APIRouter, Depends, HTTPException, Query

import auth
from db import get_db
from validation import INT64_MAX, INT64_MIN

router = APIRouter(tags=["readings"])

LIMIT_DEFAULT = 1000
LIMIT_MAX = 10000


def _parse_cursor(cursor: str | None) -> int | None:
    # 커서는 앞 페이지 마지막 항목의 seq 를 10진수 글자로 담는다
    if cursor is None:
        return None
    if re.fullmatch(r"-?[0-9]{1,19}", cursor) and INT64_MIN <= int(cursor) <= INT64_MAX:
        return int(cursor)
    raise HTTPException(422, "invalid cursor")


@router.get("/readings", dependencies=[Depends(auth.current_user)])
def list_readings(
    device_id: str = Query(...),
    frm: int | None = Query(None, alias="from", ge=INT64_MIN, le=INT64_MAX),
    to: int | None = Query(None, ge=INT64_MIN, le=INT64_MAX),
    limit: int = Query(LIMIT_DEFAULT, ge=1, le=LIMIT_MAX),
    cursor: str | None = Query(None),
) -> dict:
    after_seq = _parse_cursor(cursor)
    db = get_db()
    if not db.device_exists(device_id):
        raise HTTPException(404, "device not found")
    # 한 건 더 읽어 다음 페이지가 있는지 본다
    items = db.readings(device_id, after_seq, frm, to, limit + 1)
    more = len(items) > limit
    items = items[:limit]
    return {"items": items, "next": str(items[-1]["seq"]) if more else None}
