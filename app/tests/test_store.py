"""저장 · 중복 제거 (03-D1) · 24시간 삭제 (03-D4, C12) · 수집 파이프라인."""
import asyncio
import json

import pytest

import ingest
from db import RETENTION_MS, Database
from ingest import Pipeline

PREFIX = "inu/s03bf"


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "t.db"))


def reading(seq, received_at=1000, device="co2-01", data=None):
    return {"device_id": device, "type": "co2", "room": "r405", "seq": seq, "ts": 5,
            "received_at": received_at, "data": data or {"co2": 800 + seq}}


def test_duplicates_are_stored_once(db):
    stored = db.write_batch([reading(1), reading(2), reading(1)], [])
    assert [r["seq"] for r in stored] == [1, 2]
    assert db.write_batch([reading(2), reading(3)], []) == [reading(3)]
    assert [r["seq"] for r in db.readings("co2-01", None, None, None, 100)] == [1, 2, 3]


def test_same_seq_on_other_device_is_not_duplicate(db):
    assert len(db.write_batch([reading(1), reading(1, device="co2-02")], [])) == 2


def test_data_round_trips_unchanged(db):
    data = {"hz": 50, "fields": ["ax", "ay", "az", "gx", "gy", "gz"],
            "samples": [[0.1, -0.000123, 0.98, 12.3456789, -0.4, 1e-7]], "x": None, "t": "한글"}
    db.write_batch([reading(1, data=data)], [])
    assert db.readings("co2-01", None, None, None, 10)[0]["data"] == data


def test_devices_registered_from_reading_and_status(db):
    assert not db.device_exists("co2-01")
    db.write_batch([reading(1)], [])
    db.write_batch([], [{"device_id": "door-01", "type": "door", "room": "lab1",
                         "status": "online", "received_at": 5}])
    assert db.device_exists("co2-01") and db.device_exists("door-01")


def test_retention_deletes_only_older_than_24h(db):
    now = 10 * RETENTION_MS
    cutoff = now - RETENTION_MS
    db.write_batch([reading(1, cutoff - 1), reading(2, cutoff), reading(3, now)], [])
    assert db.delete_older_than(cutoff) == 1
    assert [r["seq"] for r in db.readings("co2-01", None, None, None, 10)] == [2, 3]


def raw(seq, room="r405", **override):
    m = {"device_id": "co2-01", "type": "co2", "room": "r405", "seq": seq, "ts": 1,
         "data": {"co2": 900}, **override}
    return (f"{PREFIX}/{room}/co2/co2-01", json.dumps(m).encode(), 1000 + seq)


def test_pipeline_validates_dedupes_and_notifies(db, monkeypatch):
    seen = []
    statuses = []
    monkeypatch.setattr(ingest, "on_new_readings", [seen.extend])
    monkeypatch.setattr(ingest, "on_status", [statuses.append])
    p = Pipeline(db, PREFIX)
    batch = [
        raw(1), raw(1),                                        # dup
        raw(2, room="R405"),                                   # topic-typo: 저장
        raw(3, data={"co2": 99999}),                           # 범위 밖
        (f"{PREFIX}/r405/co2/co2-01", b'{"seq":', 9),          # 잘린 JSON
        raw(4, room="r611"),                                   # 다른 방: 버림
        (f"{PREFIX}/r405/co2/co2-01/status", b"online", 10),
        ("other/topic", b"x", 11),
    ]
    stored = asyncio.run(p.process(batch))
    assert [r["seq"] for r in stored] == [1, 2]
    assert [r["seq"] for r in seen] == [1, 2]                  # 새로 저장된 것만 넘긴다
    assert statuses[0]["status"] == "online"
    assert [r["seq"] for r in db.readings("co2-01", None, None, None, 10)] == [1, 2]
