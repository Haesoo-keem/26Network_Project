import time

import jwt
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

import auth
from config import load_or_create_secret, load_settings, settings
from main import app

client = TestClient(app)

# 권한 의존성 확인용 시험 앱. 제출 앱에는 시험용 라우트를 두지 않는다.
probe = FastAPI()


@probe.get("/any", dependencies=[Depends(auth.current_user)])
def any_user():
    return {}


@probe.get("/manager", dependencies=[Depends(auth.require_manager)])
def manager_only():
    return {}


probe_client = TestClient(probe)


def login(username, password):
    return client.post("/api/v1/auth/login", json={"username": username, "password": password})


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def token_for(role):
    return login(role, f"{role}-test-pw").json()["access_token"]


def forged(key=None, **override):
    claims = {"iss": auth.ISSUER, "aud": auth.AUDIENCE, "sub": "manager", "role": "manager",
              "exp": int(time.time()) + 60, **override}
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key or settings.jwt_secret, algorithm="HS256")


def test_health():
    r = client.get("/api/v1/health")
    assert (r.status_code, r.json()) == (200, {"status": "ok"})


def test_static_and_docs_coexist_with_api():
    assert client.get("/").status_code == 200
    assert client.get("/docs").status_code == 200


def test_unknown_api_path_is_json_404():
    r = client.get("/api/v1/nope")
    assert r.status_code == 404
    assert r.json()


@pytest.mark.parametrize("role", ["viewer", "manager"])
def test_login(role):
    r = login(role, f"{role}-test-pw")
    assert r.status_code == 200
    body = r.json()
    assert body["token_type"] == "bearer"
    assert body["role"] == role
    assert body["access_token"]


@pytest.mark.parametrize(
    "username,password",
    [("viewer", "wrong"), ("viewer", "manager-test-pw"), ("admin", "viewer-test-pw"), ("viewer", ""), ("viewer", "비밀번호")],
)
def test_login_failure(username, password):
    r = login(username, password)
    assert r.status_code == 401
    assert r.json()


@pytest.mark.parametrize("body", [{}, {"username": "viewer"}, {"password": "x"}])
def test_login_missing_field(body):
    assert client.post("/api/v1/auth/login", json=body).status_code == 422


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Basic abc"}, {"Authorization": "Bearer"}, {"Authorization": "Bearer x.y.z"}],
)
def test_missing_or_malformed_token(headers):
    assert probe_client.get("/any", headers=headers).status_code == 401


@pytest.mark.parametrize(
    "token",
    [
        forged(key="another-key-that-is-long-enough-for-hs256"),
        forged(exp=int(time.time()) - 60),
        forged(exp=None),
        forged(role="admin"),
        jwt.encode({"sub": "manager", "role": "manager", "exp": int(time.time()) + 60}, None, algorithm="none"),
        forged(iss=None),
        forged(iss="other"),
        forged(aud=None),
        forged(aud="other"),
    ],
    ids=["wrong-key", "expired", "no-exp", "unknown-role", "alg-none", "no-iss", "wrong-iss", "no-aud", "wrong-aud"],
)
def test_rejected_token(token):
    assert probe_client.get("/any", headers=bearer(token)).status_code == 401


def test_roles():
    viewer, manager = token_for("viewer"), token_for("manager")
    assert probe_client.get("/any", headers=bearer(viewer)).status_code == 200
    assert probe_client.get("/any", headers=bearer(manager)).status_code == 200
    assert probe_client.get("/manager", headers=bearer(viewer)).status_code == 403
    assert probe_client.get("/manager", headers=bearer(manager)).status_code == 200


def test_token_lifetime_is_12_hours():
    claims = jwt.decode(token_for("viewer"), settings.jwt_secret, algorithms=["HS256"], audience=auth.AUDIENCE)
    assert claims["exp"] - claims["iat"] == 12 * 60 * 60


def test_empty_jwt_secret_is_random_and_kept(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "a" / "app.db"))
    (tmp_path / "a").mkdir()
    first = load_settings().jwt_secret
    assert len(first) >= 32
    assert load_settings().jwt_secret == first          # 재시작해도 같은 키
    assert (tmp_path / "a" / "jwt_secret").stat().st_mode & 0o777 == 0o600

    monkeypatch.setenv("DB_PATH", str(tmp_path / "b" / "app.db"))
    (tmp_path / "b").mkdir()
    assert load_settings().jwt_secret != first          # 새 볼륨은 새 키


def test_short_saved_secret_is_replaced(tmp_path):
    path = tmp_path / "jwt_secret"
    path.write_text("")
    secret = load_or_create_secret(path)
    assert len(secret) >= 32
    assert path.read_text() == secret


def test_unwritable_secret_path_still_gives_random_key(tmp_path):
    path = tmp_path / "missing" / "jwt_secret"
    assert len(load_or_create_secret(path)) >= 32
    assert not path.exists()


def test_env_jwt_secret_wins(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "x" * 40)
    assert load_settings().jwt_secret == "x" * 40


def test_token_issued_slightly_in_future_is_accepted():
    # 시계가 몇 초 뒤로 간 경우: 방금 만든 토큰의 iat 가 현재보다 미래가 된다
    token = forged(iat=int(time.time()) + 5)
    assert probe_client.get("/any", headers=bearer(token)).status_code == 200
