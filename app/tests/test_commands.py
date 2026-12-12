"""08: 환기장치 제어 · 멱등성."""
import asyncio
import json
import uuid

import pytest
from fastapi.testclient import TestClient

import commands
from db import Database, get_db
from main import app

PREFIX = "t/p"


def reading(device_id, state, received_at, seq, kind="vent", room="r1"):
    return {"device_id": device_id, "type": kind, "room": room, "seq": seq, "ts": 0,
            "received_at": received_at, "data": {"state": state}}


class Vent:
    """발행을 받아 ack · 측정값으로 답하는 가짜 환기장치."""

    def __init__(self, db, ack=True, apply=True, result="ok", delay=0.0, connected=True):
        self.db, self.ack, self.apply, self.result = db, ack, apply, result
        self.delay, self.connected = delay, connected
        self.sent = []
        self.service = None
        self.seq = 100

    def publish(self, topic, payload):
        if not self.connected:
            return False
        cmd = json.loads(payload)
        self.sent.append((topic, cmd))
        asyncio.get_running_loop().call_later(self.delay, self.answer, cmd)
        return True

    def answer(self, cmd):
        if self.apply:
            self.seq += 1
            self.db.write_batch([reading("vent-01", cmd["action"], commands.now_ms(), self.seq)], [])
        if self.ack:
            body = {"cmd_id": cmd["cmd_id"], "result": self.result,
                    "state": cmd["action"] if self.apply else "off"}
            self.service.on_ack("vent-01", json.dumps(body).encode(), 0)


def make(tmp_path, wait=0.2, **kw):
    db = Database(str(tmp_path / "c.db"))
    db.write_batch([reading("vent-01", "off", commands.now_ms() - 5000, 1)], [])
    vent = Vent(db, **kw)
    vent.service = commands.CommandService(db, vent.publish, PREFIX, wait_seconds=wait)
    return db, vent, vent.service


DEV = {"device_id": "vent-01", "type": "vent", "room": "r1"}


def run(service, action="on", key=None):
    return service.submit(DEV, action, "manager", key)


def test_ack_returns_acked_and_publishes_to_the_room_topic(tmp_path):
    _, vent, svc = make(tmp_path)
    r = asyncio.run(run(svc))
    assert (r["result"], r["state"]) == ("acked", "on")
    assert vent.sent == [(f"{PREFIX}/r1/vent/vent-01/cmd", {"cmd_id": r["cmd_id"], "action": "on"})]


def test_no_ack_is_confirmed_by_state_received_after_publish(tmp_path):
    _, _, svc = make(tmp_path, ack=False)
    r = asyncio.run(run(svc))
    assert (r["result"], r["state"]) == ("state_confirmed", "on")


def test_old_state_is_not_a_confirmation(tmp_path):
    # 이미 off 인 vent 에 off 를 보냈는데 아무 것도 오지 않는다 (silent)
    _, _, svc = make(tmp_path, ack=False, apply=False)
    r = asyncio.run(run(svc, "off"))
    assert (r["result"], r["state"]) == ("failed", "off")


def test_rejected_ack_is_failed(tmp_path):
    _, _, svc = make(tmp_path, apply=False, result="rejected")
    r = asyncio.run(run(svc))
    assert (r["result"], r["state"]) == ("failed", "off")


def test_publish_failure_is_failed_without_waiting(tmp_path):
    _, vent, svc = make(tmp_path, wait=30, connected=False)
    r = asyncio.run(asyncio.wait_for(run(svc), 2))
    assert r["result"] == "failed" and vent.sent == []


def test_state_is_null_when_never_received(tmp_path):
    db = Database(str(tmp_path / "n.db"))
    svc = commands.CommandService(db, lambda t, p: True, PREFIX, wait_seconds=0.05)
    assert asyncio.run(run(svc))["state"] is None


@pytest.mark.parametrize("payload", [b"not json", b"[]", b'{"result":"ok"}',
                                     b'{"cmd_id":["x"],"result":"ok"}', b'{"cmd_id":"nope","result":"ok"}'])
def test_bad_or_unknown_ack_is_ignored(tmp_path, payload):
    _, _, svc = make(tmp_path)
    svc.on_ack("vent-01", payload, 0)


def test_concurrent_same_key_publishes_once(tmp_path):
    _, vent, svc = make(tmp_path, delay=0.05)

    async def both():
        return await asyncio.gather(run(svc, "on", "k"), run(svc, "off", "k"))

    a, b = asyncio.run(both())
    assert a == b and len(vent.sent) == 1


def test_same_key_later_and_after_restart_returns_first_response(tmp_path):
    db, vent, svc = make(tmp_path)
    first = asyncio.run(run(svc, "on", "k"))
    assert asyncio.run(run(svc, "off", "k")) == first        # 08-D4
    restarted = commands.CommandService(db, vent.publish, PREFIX, wait_seconds=0.2)
    assert asyncio.run(run(restarted, "on", "k")) == first
    assert len(vent.sent) == 1


def test_key_expires_after_ten_minutes(tmp_path, monkeypatch):
    _, vent, svc = make(tmp_path)
    first = asyncio.run(run(svc, "on", "k"))
    real = commands.now_ms
    monkeypatch.setattr(commands, "now_ms", lambda: real() + commands.IDEMPOTENCY_MS + 1000)
    assert asyncio.run(run(svc, "on", "k"))["cmd_id"] != first["cmd_id"]
    assert len(vent.sent) == 2


def test_key_left_unfinished_by_a_crash_is_failed_without_republish(tmp_path):
    db, vent, svc = make(tmp_path)
    db.add_command("c-old", "vent-01", "on", "manager", "k", commands.now_ms())
    r = asyncio.run(run(svc, "on", "k"))
    assert r == {"cmd_id": "c-old", "result": "failed", "state": "off"}
    assert vent.sent == []


def test_cancelled_request_still_records_the_result(tmp_path):
    db, _, svc = make(tmp_path, delay=0.05)

    async def scenario():
        t = asyncio.create_task(run(svc, "on", "k"))
        await asyncio.sleep(0.02)
        t.cancel()
        await asyncio.sleep(0.2)

    asyncio.run(scenario())
    assert db.command_by_key("k", 0)["result"] == "acked"


# ---- API 권한 · 입력 ----

def login(c, who):
    r = c.post("/api/v1/auth/login", json={"username": who, "password": f"{who}-test-pw"})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_api_codes_and_response(monkeypatch):
    suffix = uuid.uuid4().hex[:6]
    vid, eid = f"vent-{suffix}", f"env-{suffix}"
    get_db().write_batch([reading(vid, "off", commands.now_ms(), 1),
                          reading(eid, "off", commands.now_ms(), 1, kind="env")], [])
    url = f"/api/v1/devices/{vid}/commands"
    with TestClient(app) as c:
        monkeypatch.setattr(commands, "service",
                            commands.CommandService(get_db(), lambda t, p: False, PREFIX))
        v, m = login(c, "viewer"), login(c, "manager")
        on = {"action": "on"}
        assert c.post(url, json=on).status_code == 401
        assert c.post(url, json=on, headers=v).status_code == 403
        assert c.post("/api/v1/devices/nope/commands", json=on, headers=m).status_code == 404
        assert c.post(f"/api/v1/devices/{eid}/commands", json=on, headers=m).status_code == 422
        for bad in ({"action": "open"}, {}, {"action": 1}, []):
            assert c.post(url, json=bad, headers=m).status_code == 422
        r = c.post(url, json=on, headers=m)
        assert r.status_code == 200
        assert set(r.json()) == {"cmd_id", "result", "state"}
        assert (r.json()["result"], r.json()["state"]) == ("failed", "off")
