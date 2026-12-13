"""로그인, JWT 발급·검증, 역할 검사."""
import hmac
import logging
import time

import jwt
from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from config import settings

ALGORITHM = "HS256"
# 발급자와 대상 (강의 8.7 검증 순서 ⑤)
ISSUER = "smart-campus"
AUDIENCE = "smart-campus-api"
# SSE 전용 토큰 (10, 안내서 87행 '짧은 수명 토큰'). 대상이 달라 API 에는 쓸 수 없고 /events 만 열 수 있다
SSE_AUDIENCE = "smart-campus-sse"
SSE_TTL_SECONDS = 5 * 60
# 시계가 잠깐 뒤로 가면(WSL2·VM 시간 동기화) 방금 만든 토큰의 iat 가 "미래"가 되어 거부된다.
# 그 오차를 받아 준다. 만료 판정도 이만큼 늦어지지만 12시간 토큰에는 영향이 없다.
LEEWAY_SECONDS = 10
log = logging.getLogger("auth")
ROLES = ("viewer", "manager")

router = APIRouter(prefix="/auth", tags=["auth"])
# auto_error=False: 토큰이 없을 때의 상태 코드를 직접 401 로 정한다
bearer = HTTPBearer(auto_error=False)


class LoginRequest(BaseModel):
    username: str
    password: str


class LoginResponse(BaseModel):
    access_token: str
    token_type: str
    role: str


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(401, detail, headers={"WWW-Authenticate": "Bearer"})


def _check_password(username: str, password: str) -> bool:
    expected = {"viewer": settings.viewer_pw, "manager": settings.manager_pw}.get(username)
    # 비밀번호가 설정되지 않은 계정은 로그인할 수 없다
    if not expected:
        return False
    return hmac.compare_digest(password.encode("utf-8", "replace"), expected.encode("utf-8"))


class SseTokenResponse(BaseModel):
    token: str
    expires_in: int


def create_token(username: str, role: str, audience: str = AUDIENCE, ttl_seconds: int | None = None) -> str:
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": audience, "sub": username, "role": role,
              "iat": now, "exp": now + (ttl_seconds or settings.jwt_ttl_seconds)}
    return jwt.encode(claims, settings.jwt_secret, algorithm=ALGORITHM)


def decode_token(token: str, audiences: tuple[str, ...] = (AUDIENCE,)) -> dict:
    """유효한 토큰이면 claims 를, 아니면 401 을 낸다."""
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[ALGORITHM],
            options={"require": ["iss", "aud", "sub", "role", "exp"]},
            issuer=ISSUER,
            audience=list(audiences),
            leeway=LEEWAY_SECONDS,
        )
    except jwt.PyJWTError as e:
        log.info("토큰 거부: %s", type(e).__name__)
        raise _unauthorized("invalid token") from None
    if claims["role"] not in ROLES:
        raise _unauthorized("invalid token")
    return claims


def current_user(cred: HTTPAuthorizationCredentials | None = Depends(bearer)) -> dict:
    """viewer · manager 모두 허용."""
    if cred is None:
        raise _unauthorized("authentication required")
    return decode_token(cred.credentials)


def require_manager(user: dict = Depends(current_user)) -> dict:
    if user["role"] != "manager":
        raise HTTPException(403, "manager role required")
    return user


@router.post("/login", response_model=LoginResponse)
def login(body: LoginRequest) -> LoginResponse:
    if not _check_password(body.username, body.password):
        raise _unauthorized("invalid username or password")
    # 계정이 둘뿐이라 사용자 이름이 곧 역할이다
    role = body.username
    return LoginResponse(access_token=create_token(body.username, role), token_type="bearer", role=role)


@router.post("/sse-token", response_model=SseTokenResponse)
def sse_token(user: dict = Depends(current_user)) -> SseTokenResponse:
    token = create_token(user["sub"], user["role"], SSE_AUDIENCE, SSE_TTL_SECONDS)
    return SseTokenResponse(token=token, expires_in=SSE_TTL_SECONDS)
