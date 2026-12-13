"""05: 경보 조건 · 구간 병합 · door 120초 · 재시작 복원 · /alerts."""
import asyncio

import pytest
from fastapi.testclient import TestClient

import alerts
from alerts import AlertEngine, condition
from db import RETENTION_MS, Database, get_db
from main import app

S = 1000  # 1초 = 1000 ms
T0 = 1_000_000


def rd(kind, data, t, device=None, seq=[0]):
    seq[0] += 1
    return {"device_id": device or f"{kind}-01", "type": kind, "room": "r405", "seq": seq[0], "ts": 5,
            "received_at": t, "data": data}


def temp(v, t, device="env-01"):
    return rd("env", {"temperature": v, "humidity": 40}, t, device)


def types(result):
    return [a["type"] for a in result[0]]


# ---- 조건 (경계값) ----

@pytest.mark.parametrize("kind,data,expected", [
    ("env", {"temperature": 29.9}, False), ("env", {"temperature": 30.0}, True),
    ("env", {"temperature": 30.1}, True),
    ("co2", {"co2": 2499}, False), ("co2", {"co2": 2500}, True),
    ("power", {"power": 599.9}, False), ("power", {"power": 600}, True),
    ("occupancy", {"count": 46, "capacity": 46}, False), ("occupancy", {"count": 47, "capacity": 46}, True),
    ("imu", {"samples": [[0, 0, 1, 0, 0, 0]]}, False),
    ("imu", {"samples": [[0, 0, 2.49, 0, 0, 0]]}, False),
    ("imu", {"samples": [[0, 0, 2.5, 0, 0, 0]]}, True),
    ("imu", {"samples": [[0, 0, 1, 0, 0, 0], [1.5, 1.5, 1.5, 9, 9, 9]]}, True),  # 샘플 하나만 넘어도 (√6.75=2.598)
    ("imu", {"samples": [[1.5, 1.5, 1.2, 0, 0, 0]]}, False),   # √5.94=2.437 → 아님
    ("imu", {"samples": [[0, 0, 1, 50, 50, 50]]}, False),       # 자이로 값은 보지 않는다
])
def test_condition(kind, data, expected):
    assert (condition(kind, data) is not None) is expected


def test_vent_power_is_not_overload():
    e = AlertEngine()
    assert e.handle([rd("vent", {"state": "on", "power": 900}, T0, "vent-01")]) == ([], [])


def test_message_shows_the_value():
    assert condition("co2", {"co2": 2731}) == "CO2 2731ppm"


# ---- 구간 ----

def test_continuous_hits_make_one_alert():
    e = AlertEngine()
    got = []
    for i in range(100):
        got += e.handle([temp(31, T0 + i * S)])[0]
    assert len(got) == 1 and got[0]["started_at"] == T0 and got[0]["type"] == "overheat"


def test_started_at_is_first_hit_time_and_below_threshold_makes_none():
    e = AlertEngine()
    assert e.handle([temp(29, T0), temp(29.9, T0 + S)])[0] == []
    a = e.handle([temp(30, T0 + 2 * S), temp(32, T0 + 3 * S)])[0]
    assert [x["started_at"] for x in a] == [T0 + 2 * S]


def test_merge_within_60_seconds_inclusive():
    e = AlertEngine()
    assert len(e.handle([temp(31, T0)])[0]) == 1
    e.handle([temp(25, T0 + 10 * S)])                       # 구간 끝 = 10초
    assert e.handle([temp(31, T0 + 70 * S)])[0] == []        # 정확히 60초 뒤 = 같은 구간 (계약 '60초 안에')


def test_new_episode_after_more_than_60_seconds():
    e = AlertEngine()
    e.handle([temp(31, T0), temp(25, T0 + 10 * S)])
    assert len(e.handle([temp(31, T0 + 70 * S + 1)])[0]) == 1


def test_end_is_first_non_hit_message():
    e = AlertEngine()
    e.handle([temp(31, T0), temp(25, T0 + 10 * S), temp(25, T0 + 50 * S)])   # 두 번째 불만족은 끝을 옮기지 않는다
    assert len(e.handle([temp(31, T0 + 75 * S)])[0]) == 1                    # 10초부터 65초 → 새 구간


def test_gap_is_counted_from_the_latest_end_after_a_merge():
    e = AlertEngine()
    e.handle([temp(31, T0), temp(25, T0 + 10 * S), temp(31, T0 + 50 * S), temp(25, T0 + 60 * S)])
    assert e.handle([temp(31, T0 + 119 * S)])[0] == []        # 60초 끝에서 59초
    e.handle([temp(25, T0 + 130 * S)])
    assert len(e.handle([temp(31, T0 + 191 * S)])[0]) == 1    # 130초 끝에서 61초


def test_silence_does_not_end_an_episode():
    e = AlertEngine()
    e.handle([temp(31, T0)])
    assert e.handle([temp(31, T0 + 3600 * S)])[0] == []       # 데이터가 한 시간 끊겨도 같은 구간 (05-D3)


def test_non_hit_without_episode_does_nothing():
    e = AlertEngine()
    assert e.handle([temp(25, T0), temp(25, T0 + S)]) == ([], [])


def test_devices_are_independent():
    e = AlertEngine()
    a = e.handle([temp(31, T0, "env-01"), temp(31, T0, "env-02")])[0]
    assert sorted(x["device_id"] for x in a) == ["env-01", "env-02"]


# ---- door ----

def door(state, t, device="door-01"):
    return rd("door", {"state": state}, t, device)


def test_door_alert_after_120_seconds_without_more_messages():
    e = AlertEngine()
    e.handle([door("open", T0)])
    assert e.tick(T0 + 119_999)[0] == []
    a = e.tick(T0 + 120_000)[0]
    assert len(a) == 1 and a[0]["type"] == "door_open_long" and a[0]["started_at"] == T0 + 120_000
    assert e.tick(T0 + 200_000)[0] == []                      # 같은 열림에서 한 번만


def test_repeated_open_does_not_restart_the_timer():
    e = AlertEngine()
    e.handle([door("open", T0), door("open", T0 + 50 * S), door("open", T0 + 100 * S)])
    assert len(e.tick(T0 + 120 * S)[0]) == 1


def test_closed_before_120_seconds_cancels():
    e = AlertEngine()
    e.handle([door("open", T0), door("closed", T0 + 60 * S)])
    assert e.tick(T0 + 500 * S)[0] == []


def test_reopen_needs_a_new_120_seconds():
    e = AlertEngine()
    e.handle([door("open", T0)])
    assert len(e.tick(T0 + 121 * S)[0]) == 1
    e.handle([door("closed", T0 + 130 * S), door("open", T0 + 200 * S)])
    assert e.tick(T0 + 319 * S)[0] == []
    assert len(e.tick(T0 + 320 * S)[0]) == 1


# ---- 저장 · 재시작 복원 ----

@pytest.fixture
def db(tmp_path):
    d = Database(str(tmp_path / "t.db"))
    d.write_batch([temp(25, T0), door("closed", T0)], [])     # devices 에 방을 등록
    return d


async def feed(engine, readings):
    await engine.on_readings(readings)


def test_restart_does_not_duplicate_alert_in_same_episode(db):
    e1 = AlertEngine(db)
    asyncio.run(feed(e1, [temp(31, T0 + S)]))
    assert len(db.alerts(None, None)) == 1
    e2 = AlertEngine(db)                                       # 재시작
    asyncio.run(feed(e2, [temp(32, T0 + 2 * S)]))
    assert len(db.alerts(None, None)) == 1


def test_restart_keeps_merge_window(db):
    e1 = AlertEngine(db)
    asyncio.run(feed(e1, [temp(31, T0 + S), temp(25, T0 + 10 * S)]))
    e2 = AlertEngine(db)
    asyncio.run(feed(e2, [temp(31, T0 + 60 * S)]))            # 끝에서 50초
    assert len(db.alerts(None, None)) == 1
    asyncio.run(feed(e2, [temp(25, T0 + 70 * S)]))
    e3 = AlertEngine(db)
    asyncio.run(feed(e3, [temp(31, T0 + 140 * S)]))           # 끝에서 70초
    assert len(db.alerts(None, None)) == 2


def test_door_closed_just_after_120_seconds_before_tick():
    e = AlertEngine()
    e.handle([door("open", T0)])
    a = e.handle([door("closed", T0 + 120_028)])[0]
    assert len(a) == 1 and a[0]["type"] == "door_open_long" and a[0]["started_at"] == T0 + 120_000
    assert e.tick(T0 + 121 * S)[0] == []


def test_door_closed_just_before_120_seconds_no_alert():
    e = AlertEngine()
    e.handle([door("open", T0)])
    assert e.handle([door("closed", T0 + 119_999)])[0] == []


def test_door_closed_queued_while_app_was_down_no_alert():
    e = AlertEngine()
    e.handle([door("open", T0)])
    e.ready_ms = T0 + 200 * S                     # 120초 지점이 앱이 켜지기 전
    assert e.handle([door("closed", T0 + 200 * S)])[0] == []


def test_restart_keeps_door_timer_and_does_not_repeat(db):
    e1 = AlertEngine(db)
    asyncio.run(feed(e1, [door("open", T0)]))
    e2 = AlertEngine(db)
    alerts_, dirty = e2.tick(T0 + 120 * S)
    asyncio.run(e2._persist(alerts_, dirty))
    assert len(db.alerts(None, None)) == 1
    e3 = AlertEngine(db)
    assert e3.tick(T0 + 300 * S)[0] == []


def test_saved_alert_has_unique_id_room_and_fields(db):
    e = AlertEngine(db)
    asyncio.run(feed(e, [temp(31, T0 + S), rd("env", {"temperature": 31, "humidity": 40}, T0 + S, "env-09")]))
    items = db.alerts(None, None)
    assert len({a["alert_id"] for a in items}) == 2
    assert all(a["alert_id"].startswith("a-") for a in items)
    first = [a for a in items if a["device_id"] == "env-01"][0]
    assert set(first) == {"alert_id", "type", "device_id", "room", "started_at", "created_at", "message"}
    assert first["room"] == "r405" and first["started_at"] == T0 + S


def test_alerts_filter_and_retention(db):
    db.save_alerts([{"type": "overheat", "device_id": "env-01", "started_at": 1, "created_at": c, "message": "m"}
                    for c in (1000, 2000, 3000)], [])
    assert [a["created_at"] for a in db.alerts(1500, 2500)] == [2000]
    assert [a["created_at"] for a in db.alerts(None, 2000)] == [1000, 2000]
    db.delete_older_than(2500)
    assert [a["created_at"] for a in db.alerts(None, None)] == [3000]
    assert RETENTION_MS == 24 * 60 * 60 * 1000


def test_pipeline_feeds_engine_in_order_and_skips_duplicates(db, monkeypatch):
    import ingest
    seen = []

    async def hook(rows):
        seen.append([r["seq"] for r in rows])

    monkeypatch.setattr(ingest, "on_new_readings_async", [hook])
    monkeypatch.setattr(ingest, "on_new_readings", [])
    p = ingest.Pipeline(db, "inu/s03bf")
    msg = b'{"device_id":"env-01","type":"env","room":"r405","seq":%d,"ts":5,"data":{"temperature":31,"humidity":40}}'
    batch = [("inu/s03bf/r405/env/env-01", msg % 1, 1), ("inu/s03bf/r405/env/env-01", msg % 1, 2),
             ("inu/s03bf/r405/env/env-01", msg % 2, 3)]
    asyncio.run(p.process(batch))
    assert seen == [[1, 2]]


# ---- /alerts ----

client = TestClient(app)


def login(role="viewer"):
    r = client.post("/api/v1/auth/login", json={"username": role, "password": f"{role}-test-pw"})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_alerts_requires_token():
    assert client.get("/api/v1/alerts").status_code == 401
    assert client.get("/api/v1/alerts", headers={"Authorization": "Bearer a.b.c"}).status_code == 401


def test_alerts_api_shape_filter_and_422():
    base = 7_000_000_000_000
    get_db().save_alerts([{"type": "co2_high", "device_id": "co2-77", "started_at": base, "created_at": base + c,
                           "message": "CO2 2731ppm"} for c in (1, 2, 3)], [])
    for role in ("viewer", "manager"):
        r = client.get("/api/v1/alerts", params={"from": base, "to": base + 2}, headers=login(role))
        assert r.status_code == 200
        items = r.json()["items"]
        assert [i["created_at"] for i in items] == [base + 1, base + 2]
        assert set(items[0]) == {"alert_id", "type", "device_id", "room", "started_at", "created_at", "message"}
    assert client.get("/api/v1/alerts", params={"from": "abc"}, headers=login()).status_code == 422
    assert client.get("/api/v1/alerts", headers=login()).status_code == 200


# ---- 재시작 직후 ----

def test_door_check_waits_for_queued_closed_after_restart(db, monkeypatch):
    old = AlertEngine(db)
    asyncio.run(old.on_readings([rd("door", {"state": "open"}, T0)]))
    monkeypatch.setattr(alerts, "STARTUP_GRACE_SECONDS", 0.2)
    monkeypatch.setattr(alerts, "CHECK_SECONDS", 0.01)

    async def restart():
        e = AlertEngine(db)                                    # 열린 지 오래된 상태를 복원
        task = asyncio.create_task(e.run())
        await asyncio.sleep(0.05)
        await e.on_readings([rd("door", {"state": "closed"}, alerts.now_ms())])  # 보관분 도착
        await asyncio.sleep(0.3)
        task.cancel()

    asyncio.run(restart())
    assert db.alerts(None, None) == []
