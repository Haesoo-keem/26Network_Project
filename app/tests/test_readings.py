"""GET /api/v1/readings (03 C8 · C9, CONTRACT.md 2절)."""
import pytest
from fastapi.testclient import TestClient

from db import get_db
from main import app

client = TestClient(app)
URL = "/api/v1/readings"
DEVICE = "env-77"  # 다른 테스트와 겹치지 않는 기기


def headers(role="viewer"):
    r = client.post("/api/v1/auth/login", json={"username": role, "password": f"{role}-test-pw"})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture(scope="module", autouse=True)
def seed():
    rows = [{"device_id": DEVICE, "type": "env", "room": "r405", "seq": s, "ts": 100 + s,
             "received_at": 1000 + 10 * s, "data": {"temperature": 20 + s / 10, "humidity": 40}}
            for s in range(1, 11)]
    get_db().write_batch(rows, [])


def get(params, role="viewer"):
    return client.get(URL, params=params, headers=headers(role))


def test_shape_and_order():
    r = get({"device_id": DEVICE})
    assert r.status_code == 200
    body = r.json()
    assert body["next"] is None
    assert [i["seq"] for i in body["items"]] == list(range(1, 11))
    assert body["items"][0] == {"device_id": DEVICE, "seq": 1, "ts": 101, "received_at": 1010,
                                "data": {"temperature": 20.1, "humidity": 40}}


def test_manager_can_read():
    assert get({"device_id": DEVICE}, "manager").status_code == 200


@pytest.mark.parametrize("limit", [1, 3, 5, 10])
def test_pagination_walks_all_without_gaps(limit):
    seqs, cursor, pages = [], None, 0
    while True:
        params = {"device_id": DEVICE, "limit": limit, **({"cursor": cursor} if cursor else {})}
        body = get(params).json()
        seqs += [i["seq"] for i in body["items"]]
        cursor = body["next"]
        pages += 1
        if cursor is None:
            break
    assert seqs == list(range(1, 11))
    assert pages == -(-10 // limit)  # 딱 나누어 떨어질 때 빈 페이지가 없다


def test_from_to_use_received_at_inclusive():
    body = get({"device_id": DEVICE, "from": 1030, "to": 1050}).json()
    assert [i["seq"] for i in body["items"]] == [3, 4, 5]


def test_from_to_with_pagination():
    body = get({"device_id": DEVICE, "from": 1030, "limit": 2}).json()
    assert [i["seq"] for i in body["items"]] == [3, 4] and body["next"] == "4"
    body = get({"device_id": DEVICE, "from": 1030, "limit": 2, "cursor": "4"}).json()
    assert [i["seq"] for i in body["items"]] == [5, 6]


def test_unauthorized():
    assert client.get(URL, params={"device_id": DEVICE}).status_code == 401
    assert client.get(URL, params={"device_id": DEVICE},
                      headers={"Authorization": "Bearer bad"}).status_code == 401
    assert client.get(URL).status_code == 401  # 토큰 검사가 형식 검사보다 먼저


def test_unknown_device_is_404():
    assert get({"device_id": "nope-01"}).status_code == 404


@pytest.mark.parametrize("params", [
    {},                                          # device_id 누락
    {"device_id": DEVICE, "from": "abc"},
    {"device_id": DEVICE, "to": "1.5"},
    {"device_id": DEVICE, "limit": 0},
    {"device_id": DEVICE, "limit": 10001},
    {"device_id": DEVICE, "limit": "x"},
    {"device_id": DEVICE, "cursor": "abc"},
    {"device_id": DEVICE, "cursor": ""},
])
def test_bad_params_are_422(params):
    r = get(params)
    assert r.status_code == 422
    assert r.headers["content-type"].startswith("application/json")


def test_limit_max_is_allowed():
    assert get({"device_id": DEVICE, "limit": 10000}).status_code == 200
