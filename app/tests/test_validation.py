"""CONTRACT.md 4절 검증 (03 C1) 과 토픽·본문 비교 (03-D5)."""
import json

import pytest

from validation import Invalid, parse_topic, validate_reading

PREFIX = "inu/s03bf"

GOOD = {
    "env": {"temperature": 22.5, "humidity": 41.0},
    "co2": {"co2": 812},
    "occupancy": {"count": 12, "capacity": 46},
    "door": {"state": "open"},
    "power": {"power": 350.2, "energy": 1200.4},
    "imu": {"hz": 50, "fields": ["ax", "ay", "az", "gx", "gy", "gz"],
            "samples": [[0.01, -0.02, 0.98, 1.2, -0.4, 0.1]] * 10},
    "vent": {"state": "on", "power": 45.0, "last_cmd": None},
}


def topic(kind="co2", device="co2-01", room="r405", tail=None):
    t = f"{PREFIX}/{room}/{kind}/{device}" + (f"/{tail}" if tail else "")
    return parse_topic(t, PREFIX)


def msg(kind="co2", data=None, **override):
    m = {"device_id": f"{kind}-01", "type": kind, "room": "r405", "seq": 1,
         "ts": 1795447040538, "unit": {}, "data": GOOD[kind] if data is None else data}
    m.update(override)
    return {k: v for k, v in m.items() if v is not ...}


def check(kind, m=None, raw=None, room="r405"):
    payload = raw if raw is not None else json.dumps(m if m is not None else msg(kind)).encode()
    return validate_reading(topic(kind, f"{kind}-01", room), payload)


def reason(kind, m=None, raw=None, room="r405"):
    with pytest.raises(Invalid) as e:
        check(kind, m, raw, room)
    return e.value.reason


# ---- 토픽 ----

def test_parse_topic():
    assert parse_topic(f"{PREFIX}/r405/co2/co2-01", PREFIX).tail is None
    t = parse_topic(f"{PREFIX}/r405/vent/vent-01/ack", PREFIX)
    assert (t.room, t.kind, t.device_id, t.tail) == ("r405", "vent", "vent-01", "ack")
    assert parse_topic("inu/sXXXX/r405/co2/co2-01", PREFIX) is None
    assert parse_topic(f"{PREFIX}/r405/co2", PREFIX) is None
    assert parse_topic(f"{PREFIX}/r405/co2/co2-01/a/b", PREFIX) is None
    assert parse_topic(f"{PREFIX}//co2/co2-01", PREFIX) is None


# ---- 정상 메시지는 버리지 않는다 (C4) ----

@pytest.mark.parametrize("kind", list(GOOD))
def test_good_messages_pass_unchanged(kind):
    r = check(kind)
    assert r.data == GOOD[kind]
    assert (r.device_id, r.kind, r.room, r.seq) == (f"{kind}-01", kind, "r405", 1)


def test_vent_last_cmd_string_is_not_a_number_field():
    data = {"state": "off", "power": 0, "last_cmd": "a1b2c3"}
    assert check("vent", msg("vent", data)).data == data


def test_skewed_ts_is_kept():
    assert check("co2", msg("co2", ts=1795447040538 + 3_600_000)).ts == 1795447040538 + 3_600_000


# ---- 형식 ----

@pytest.mark.parametrize("raw", [b'{"device_id": "co2-01", "seq": 1', b"not json", b"[1,2]",
                                 b"\xff\xfe", b'"text"'])
def test_bad_json(raw):
    assert reason("co2", raw=raw) == "bad_json"


@pytest.mark.parametrize("field", ["device_id", "seq", "ts", "data"])
def test_missing_required_field(field):
    m = msg("co2")
    m.pop(field)
    assert reason("co2", m) == "missing_field"


@pytest.mark.parametrize("kind,field", [("env", "humidity"), ("co2", "co2"), ("occupancy", "capacity"),
                                        ("door", "state"), ("power", "energy"), ("imu", "samples"),
                                        ("vent", "state")])
def test_missing_data_field_for_kind(kind, field):
    data = dict(GOOD[kind])
    data.pop(field)
    assert reason(kind, msg(kind, data)) == "missing_field"


@pytest.mark.parametrize("kind", ["env", "co2", "occupancy", "power"])
def test_string_in_number_place(kind):
    # 시뮬레이터 malformed: data 의 모든 값을 "N/A" 로 바꾼다
    assert reason(kind, msg(kind, {k: "N/A" for k in GOOD[kind]})) == "not_number"


@pytest.mark.parametrize("value", ["812", True, None, [812], {"v": 1}])
def test_non_number_values(value):
    assert reason("co2", msg("co2", {"co2": value})) == "not_number"


@pytest.mark.parametrize("raw", [b'{"device_id":"co2-01","seq":1,"ts":1,"data":{"co2":NaN}}',
                                 b'{"device_id":"co2-01","seq":1,"ts":1,"data":{"co2":Infinity}}'])
def test_nan_and_infinity(raw):
    assert reason("co2", raw=raw) == "bad_json"


@pytest.mark.parametrize("override", [{"seq": "1"}, {"seq": 1.5}, {"seq": True}, {"ts": "x"},
                                      {"ts": None}, {"device_id": 7}, {"data": [1]}, {"data": "x"}])
def test_bad_header_types(override):
    reason("co2", msg("co2", **override))


# ---- 범위 (경계값 포함) ----

RANGE_CASES = [
    ("env", "temperature", -40, 85, {"humidity": 50}),
    ("env", "humidity", 0, 100, {"temperature": 20}),
    ("co2", "co2", 0, 10000, {}),
    ("occupancy", "count", 0, 1000, {"capacity": 46}),
    ("occupancy", "capacity", 0, 1000, {"count": 3}),
    ("power", "power", 0, 20000, {"energy": 1}),
    ("vent", "power", 0, 20000, {"state": "on", "last_cmd": None}),
]


@pytest.mark.parametrize("kind,field,lo,hi,rest", RANGE_CASES)
def test_range_boundaries(kind, field, lo, hi, rest):
    for ok in (lo, hi):
        check(kind, msg(kind, {field: ok, **rest}))
    for bad in (lo - 0.01, hi + 0.01):
        assert reason(kind, msg(kind, {field: bad, **rest})) == "out_of_range"


def test_energy_has_no_upper_limit():
    check("power", msg("power", {"power": 1, "energy": 0}))
    check("power", msg("power", {"power": 1, "energy": 10**12}))
    assert reason("power", msg("power", {"power": 1, "energy": -0.1})) == "out_of_range"


def test_out_of_range_like_simulator():
    # 시뮬레이터 malformed 의 범위 밖 값: 숫자를 모두 99999 로
    assert reason("env", msg("env", {"temperature": 99999, "humidity": 99999})) == "out_of_range"
    assert reason("vent", msg("vent", {"state": "maybe", "power": 99999, "last_cmd": None})) == "out_of_range"


@pytest.mark.parametrize("kind,good,bad", [("door", ["open", "closed"], ["ajar", "OPEN", 1]),
                                           ("vent", ["on", "off"], ["maybe", "ON", None])])
def test_state_values(kind, good, bad):
    rest = {"power": 1, "last_cmd": None} if kind == "vent" else {}
    for s in good:
        check(kind, msg(kind, {"state": s, **rest}))
    for s in bad:
        assert reason(kind, msg(kind, {"state": s, **rest})) == "out_of_range"


def imu(samples):
    return msg("imu", {"hz": 50, "fields": GOOD["imu"]["fields"], "samples": samples})


def test_imu_boundaries():
    check("imu", imu([[16, -16, 16, 2000, -2000, 2000]]))
    assert reason("imu", imu([])) == "out_of_range"                       # 샘플 0개
    assert reason("imu", imu([[0, 0, 1, 0, 0]])) == "out_of_range"        # 값 5개
    assert reason("imu", imu([[0, 0, 1, 0, 0, 0, 0]])) == "out_of_range"  # 값 7개
    assert reason("imu", imu([[16.01, 0, 0, 0, 0, 0]])) == "out_of_range"
    assert reason("imu", imu([[0, 0, -16.01, 0, 0, 0]])) == "out_of_range"
    assert reason("imu", imu([[0, 0, 0, 0, 2000.01, 0]])) == "out_of_range"
    assert reason("imu", imu([[0, 0, 0, 0, 0, -2000.01]])) == "out_of_range"
    assert reason("imu", imu([[0, 0, "1", 0, 0, 0]])) == "not_number"
    assert reason("imu", imu("N/A")) == "out_of_range"
    assert reason("imu", imu([[0, 0, 1, 0, 0, 0], "x"])) == "out_of_range"


# ---- 토픽과 본문 비교 (03-D5: 대소문자 무시, 철자가 다르면 버림) ----

def test_topic_typo_uppercase_room_is_kept_with_topic_value():
    r = check("co2", room="R405")
    assert r.room == "R405"


def test_case_insensitive_device_and_type():
    check("co2", msg("co2", device_id="CO2-01", type="CO2"))


@pytest.mark.parametrize("override", [{"room": "r611"}, {"device_id": "co2-02"}, {"type": "env"},
                                      {"room": 405}])
def test_mismatch_is_rejected(override):
    assert reason("co2", msg("co2", **override)) == "topic_mismatch"


def test_type_and_room_are_optional_in_body():
    check("co2", msg("co2", type=..., room=...))
