"""로그인, JWT 발급·검증, 역할 검사."""
import hmac
import time

import jwt
from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from config import settings

ALGORITHM = "HS256"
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


def create_token(username: str, role: str) -> str:
    now = int(time.time())
    claims = {"sub": username, "role": role, "iat": now, "exp": now + settings.jwt_ttl_seconds}
    return jwt.encode(claims, settings.jwt_secret, algorithm=ALGORITHM)


def decode_token(token: str) -> dict:
    """유효한 토큰이면 claims 를, 아니면 401 을 낸다."""
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[ALGORITHM],
            options={"require": ["sub", "role", "exp"]},
        )
    except jwt.PyJWTError:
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
