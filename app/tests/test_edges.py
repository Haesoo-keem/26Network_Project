"""DB 가 담을 수 없는 큰 정수 (11 점검에서 찾은 결함)."""
import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from db import get_db
from ingest import Pipeline
from main import app

client = TestClient(app, raise_server_exceptions=False)
HUGE = 2**63
DEVICE = "co2-88"  # 다른 테스트와 겹치지 않는 기기


def message(seq, ts=1):
    body = {"device_id": DEVICE, "seq": seq, "ts": ts, "data": {"co2": 500}}
    return (f"a/b/r/co2/{DEVICE}", json.dumps(body).encode(), 1000)


@pytest.mark.parametrize("bad", [message(HUGE), message(-HUGE - 1), message(3, HUGE)])
def test_huge_number_does_not_lose_the_batch(bad):
    stored = asyncio.run(Pipeline(get_db(), "a/b").process([bad, message(1)]))
    assert [r["seq"] for r in get_db().readings(DEVICE, None, None, None, 10)] == [1]
    assert all(r["seq"] == 1 for r in stored)


@pytest.mark.parametrize("path", [
    f"/api/v1/readings?device_id={DEVICE}&cursor=--5",
    f"/api/v1/readings?device_id={DEVICE}&cursor={HUGE}",
    f"/api/v1/readings?device_id={DEVICE}&cursor=" + "9" * 5000,
    f"/api/v1/readings?device_id={DEVICE}&from={HUGE}",
    f"/api/v1/readings?device_id={DEVICE}&to={HUGE}",
    f"/api/v1/alerts?from={HUGE}",
    f"/api/v1/alerts?to={-HUGE - 1}",
])
def test_bad_query_is_422_not_500(path):
    login = client.post("/api/v1/auth/login", json={"username": "viewer", "password": "viewer-test-pw"})
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    assert client.get(path, headers=headers).status_code == 422
