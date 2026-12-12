"""04: 상태 판정 · 방 이름 보호 · /devices."""
import pytest
from fastapi.testclient import TestClient

import status
from db import Database, get_db
from main import app

S = 1000  # 1초 = 1000 ms
T0 = 1_000_000


def d(st, last_seen, kind, now, status_at=None, started_at=0):
    return status.derive(st, last_seen, status_at, kind, now, started_at)


# ---- 판정 규칙 (순수 함수) ----

def test_online_when_data_is_fresh():
    assert d("online", T0, "env", T0 + 5 * S) == "online"


@pytest.mark.parametrize("kind,limit", [("env", 30), ("co2", 30), ("occupancy", 30),
                                        ("power", 30), ("imu", 30), ("vent", 90)])
def test_stale_boundary(kind, limit):
    assert d("online", T0, kind, T0 + limit * S) == "online"        # 딱 30초(90초)는 아직 online
    assert d("online", T0, kind, T0 + limit * S + 1) == "stale"     # 넘으면 stale


def test_door_is_never_stale():
    assert d("online", T0, "door", T0 + 3600 * S) == "online"


def test_offline_applies_to_door_and_wins_over_fresh_data():
    assert d("offline", T0, "door", T0 + S) == "offline"
    assert d("offline", T0, "env", T0 + S) == "offline"
    assert d("offline", T0, "env", T0 + 3600 * S) == "offline"


def test_data_without_status_is_online():
    assert d(None, T0, "env", T0 + S) == "online"


def test_status_only_device_counts_from_status_time():
    assert d("online", None, "env", T0 + 29 * S, status_at=T0) == "online"
    assert d("online", None, "env", T0 + 31 * S, status_at=T0) == "stale"


def test_kind_is_case_insensitive():
    assert d("online", T0, "VENT", T0 + 60 * S) == "online"


def test_restart_grace_hides_the_gap_while_app_was_down():
    # 마지막 데이터는 5분 전이지만 앱이 방금(started_at) 켜졌다 → 한동안 stale 이 아니다
    last, started = T0, T0 + 300 * S
    assert d("online", last, "env", started + 5 * S, started_at=started) == "online"
    assert d("online", last, "env", started + 30 * S, started_at=started) == "online"
    assert d("online", last, "env", started + 31 * S, started_at=started) == "stale"
    # vent 는 90초
    assert d("online", last, "vent", started + 89 * S, started_at=started) == "online"
    assert d("online", last, "vent", started + 91 * S, started_at=started) == "stale"


def test_restart_grace_does_not_hide_offline():
    assert d("offline", T0, "env", T0 + S, started_at=T0) == "offline"


def test_grace_does_not_delay_a_device_that_stops_after_start():
    started = T0
    assert d("online", started + 10 * S, "env", started + 41 * S, started_at=started) == "stale"


# ---- 저장: 방 이름 보호 · 중복도 살아 있음 신호 ----

@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "t.db"))


def reading(seq, received_at, room="r405", device="co2-01", kind="co2"):
    return {"device_id": device, "type": kind, "room": room, "seq": seq, "ts": 5,
            "received_at": received_at, "data": {"co2": 800}}


def room_of(db, device="co2-01"):
    return [x for x in db.devices() if x["device_id"] == device][0]["room"]


def test_uppercase_topic_does_not_overwrite_room(db):
    db.write_batch([reading(1, 1000)], [])
    db.write_batch([reading(2, 2000, room="R405")], [])
    assert room_of(db) == "r405"


def test_lowercase_replaces_uppercase_first_seen(db):
    db.write_batch([reading(1, 1000, room="R405")], [])
    db.write_batch([reading(2, 2000)], [])
    assert room_of(db) == "r405"


def test_real_room_change_is_followed(db):
    db.write_batch([reading(1, 1000)], [])
    db.write_batch([reading(2, 2000, room="lab1")], [])
    assert room_of(db) == "lab1"


def test_status_message_also_keeps_room(db):
    db.write_batch([reading(1, 1000)], [{"device_id": "co2-01", "type": "co2", "room": "R405",
                                         "status": "online", "received_at": 1500}])
    assert room_of(db) == "r405"


def test_duplicate_reading_refreshes_last_seen(db):
    db.write_batch([reading(1, 1000)], [])
    assert db.write_batch([reading(1, 9000)], []) == []   # 중복이라 새로 저장되진 않는다
    assert db.devices()[0]["last_seen"] == 9000


def test_last_seen_never_goes_back(db):
    db.write_batch([reading(1, 9000)], [])
    db.write_batch([reading(2, 1000)], [])
    assert db.devices()[0]["last_seen"] == 9000


def test_status_message_registers_device_without_data(db):
    db.write_batch([], [{"device_id": "env-09", "type": "env", "room": "r405",
                         "status": "online", "received_at": 1000}])
    dev = db.devices()[0]
    assert (dev["device_id"], dev["status"], dev["last_seen"], dev["status_at"]) == ("env-09", "online", None, 1000)


# ---- 추적기: 바뀔 때만 알린다 ----

def test_tracker_emits_only_on_change(db):
    db.write_batch([reading(1, T0)], [])
    tr = status.StatusTracker(db)
    assert tr.refresh(now=T0 + S) == [{"device_id": "co2-01", "status": "online"}]
    assert tr.refresh(now=T0 + 10 * S) == []
    ev = tr.refresh(now=T0 + 31 * S + 100)
    assert ev == []  # started_at 이 이후라면 유예 — 아래에서 직접 확인
    # 유예가 끝난 뒤의 상태 변화
    status._started_at = 0
    try:
        assert tr.refresh(now=T0 + 31 * S) == [{"device_id": "co2-01", "status": "stale"}]
        assert tr.refresh(now=T0 + 32 * S) == []
        db.write_batch([reading(2, T0 + 33 * S)], [])
        assert tr.refresh(now=T0 + 33 * S) == [{"device_id": "co2-01", "status": "online"}]
    finally:
        status._started_at = status.now_ms()


# ---- /devices ----

client = TestClient(app)


def login(role="viewer"):
    r = client.post("/api/v1/auth/login", json={"username": role, "password": f"{role}-test-pw"})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_devices_requires_token():
    assert client.get("/api/v1/devices").status_code == 401
    assert client.get("/api/v1/devices", headers={"Authorization": "Bearer abc.def.ghi"}).status_code == 401


def test_devices_shape_for_viewer_and_manager():
    now = status.now_ms()
    get_db().write_batch(
        [reading(1, now, device="env-88", kind="env", room="r405")],
        [{"device_id": "door-88", "type": "door", "room": "lab1", "status": "online", "received_at": now}])
    for role in ("viewer", "manager"):
        r = client.get("/api/v1/devices", headers=login(role))
        assert r.status_code == 200
        by_id = {x["device_id"]: x for x in r.json()}
        assert by_id["env-88"] == {"device_id": "env-88", "type": "env", "room": "r405",
                                   "status": "online", "last_seen": now}
        assert by_id["door-88"]["last_seen"] is None
        assert by_id["door-88"]["status"] == "online"
        assert set(by_id["env-88"]) == {"device_id", "type", "room", "status", "last_seen"}


def test_devices_shows_offline():
    now = status.now_ms()
    get_db().write_batch([], [{"device_id": "env-89", "type": "env", "room": "r405",
                               "status": "offline", "received_at": now}])
    by_id = {x["device_id"]: x for x in client.get("/api/v1/devices", headers=login()).json()}
    assert by_id["env-89"]["status"] == "offline"
