"""10. 대시보드가 쓰는 SSE 전용 토큰 · /info, 정적 화면의 안전 조건."""
import time
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient

import auth
import events
from config import settings
from main import app

client = TestClient(app)
STATIC = Path(__file__).parent.parent / "static"


def token_for(role):
    r = client.post("/api/v1/auth/login", json={"username": role, "password": f"{role}-test-pw"})
    return r.json()["access_token"]


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def sse_token_for(role):
    return client.post("/api/v1/auth/sse-token", headers=bearer(token_for(role))).json()["token"]


@pytest.mark.parametrize("role", ["viewer", "manager"])
def test_sse_token_is_short_lived_and_keeps_role(role):
    r = client.post("/api/v1/auth/sse-token", headers=bearer(token_for(role)))
    assert r.status_code == 200 and r.json()["expires_in"] == 300
    claims = auth.decode_token(r.json()["token"], (auth.SSE_AUDIENCE,))
    assert claims["role"] == role and claims["exp"] - claims["iat"] == 300


def test_sse_token_needs_login():
    assert client.post("/api/v1/auth/sse-token").status_code == 401


def test_sse_token_cannot_call_api():
    """주소에 실리는 토큰이 유출돼도 조회·제어에는 쓸 수 없다."""
    h = bearer(sse_token_for("manager"))
    assert client.get("/api/v1/devices", headers=h).status_code == 401
    assert client.get("/api/v1/info", headers=h).status_code == 401
    assert client.post("/api/v1/devices/vent-01/commands", json={"action": "on"}, headers=h).status_code == 401
    assert client.post("/api/v1/auth/sse-token", headers=h).status_code == 401


@pytest.mark.parametrize("make", [sse_token_for, token_for])
def test_events_accepts_sse_and_login_token(make, monkeypatch):
    # 스트림은 끝나지 않으므로, 보관함을 닫아 바로 끝나게 한다
    monkeypatch.setattr(events.broadcaster, "closed", True)
    assert client.get("/api/v1/events", params={"token": make("viewer")}).status_code == 200


def test_events_rejects_expired_sse_token():
    expired = jwt.encode({"iss": auth.ISSUER, "aud": auth.SSE_AUDIENCE, "sub": "viewer", "role": "viewer",
                          "exp": int(time.time()) - 60}, settings.jwt_secret, algorithm="HS256")
    assert client.get("/api/v1/events", params={"token": expired}).status_code == 401


def test_info_returns_configured_values():
    r = client.get("/api/v1/info", headers=bearer(token_for("viewer")))
    assert r.status_code == 200
    assert r.json() == {"prefix": settings.mqtt_prefix, "student_id": settings.student_id}
    assert client.get("/api/v1/info").status_code == 401


def test_static_files_are_served():
    for path in ("/", "/app.js", "/app.css"):
        assert client.get(path).status_code == 200


def test_static_files_have_no_hardcoding_or_html_injection():
    text = "\n".join(p.read_text(encoding="utf-8") for p in STATIC.iterdir() if p.is_file())
    for word in ("r405", "lab1", "r611", "inu/", "202401653", "env-01", "vent-01",
                 "innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "console."):
        assert word not in text, word
