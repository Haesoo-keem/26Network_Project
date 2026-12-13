"""측정값 메시지 검증 (CONTRACT.md 4절). 순수 함수만 둔다.

통과하지 못한 메시지는 저장·경보·SSE 에 쓰지 않고, 사유별 개수만 센다.
"""
import json
import math
from dataclasses import dataclass

# 계약 4절의 허용 범위 (경계값 포함). None 은 그쪽 한계가 없다는 뜻.
RANGES: dict[str, tuple[float | None, float | None]] = {
    "temperature": (-40, 85),
    "humidity": (0, 100),
    "co2": (0, 10000),
    "count": (0, 1000),
    "capacity": (0, 1000),
    "power": (0, 20000),
    "energy": (0, None),
}
STATES = {"door": {"open", "closed"}, "vent": {"on", "off"}}
IMU_ACCEL_MAX = 16
IMU_GYRO_MAX = 2000
# DB(SQLite)가 담을 수 있는 정수 범위. 이 밖의 seq · ts 는 쓰기를 실패시켜 같은 묶음까지 잃게 한다
INT64_MIN, INT64_MAX = -(2**63), 2**63 - 1

# 종류별로 data 에 반드시 있어야 하는 필드 (안내서 3.5).
# 여기 없는 필드(vent 의 last_cmd, imu 의 hz · fields 등)는 검사하지 않고 그대로 저장한다.
REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "env": ("temperature", "humidity"),
    "co2": ("co2",),
    "occupancy": ("count", "capacity"),
    "door": ("state",),
    "power": ("power", "energy"),
    "imu": ("samples",),
    "vent": ("state",),
}


@dataclass(frozen=True)
class Topic:
    """<prefix>/<방>/<종류>/<기기>[/꼬리] 를 나눈 것."""
    room: str
    kind: str
    device_id: str
    tail: str | None  # None = 측정값, "status" · "ack" · "cmd"


@dataclass(frozen=True)
class Reading:
    device_id: str
    kind: str
    room: str
    seq: int
    ts: int | float
    data: dict


class Invalid(Exception):
    """버려야 할 메시지. args[0] 은 개수를 셀 때 쓰는 사유."""

    @property
    def reason(self) -> str:
        return self.args[0]


def parse_topic(topic: str, prefix: str) -> Topic | None:
    """prefix 아래 토픽이면 나눠서 돌려준다. 모양이 맞지 않으면 None."""
    head = prefix.rstrip("/") + "/"
    if not topic.startswith(head):
        return None
    parts = topic[len(head):].split("/")
    if len(parts) == 3:
        tail = None
    elif len(parts) == 4:
        tail = parts[3]
    else:
        return None
    room, kind, device_id = parts[:3]
    if not (room and kind and device_id):
        return None
    return Topic(room, kind, device_id, tail)


def _reject_constant(name: str):
    # json 모듈은 NaN · Infinity 를 기본으로 받아들인다. 숫자가 아니므로 거부한다.
    raise ValueError(name)


def _is_number(v) -> bool:
    # bool 은 int 의 하위 형이지만 숫자로 취급하지 않는다
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _same(a: str, b: str) -> bool:
    return a.casefold() == b.casefold()


def _check_number(name: str, v) -> None:
    if not _is_number(v):
        raise Invalid("not_number")
    lo, hi = RANGES[name]
    if (lo is not None and v < lo) or (hi is not None and v > hi):
        raise Invalid("out_of_range")


def _check_samples(samples) -> None:
    if not isinstance(samples, list) or len(samples) < 1:
        raise Invalid("out_of_range")
    for s in samples:
        if not isinstance(s, list) or len(s) != 6:
            raise Invalid("out_of_range")
        if not all(_is_number(x) for x in s):
            raise Invalid("not_number")
        if any(abs(x) > IMU_ACCEL_MAX for x in s[:3]) or any(abs(x) > IMU_GYRO_MAX for x in s[3:]):
            raise Invalid("out_of_range")


def _check_data(kind: str, data: dict) -> None:
    for name in REQUIRED_FIELDS.get(kind, ()):
        if name not in data:
            raise Invalid("missing_field")
    for name, v in data.items():
        if name in RANGES:
            _check_number(name, v)
    if kind in STATES and "state" in data and data["state"] not in STATES[kind]:
        raise Invalid("out_of_range")
    if kind == "imu":
        _check_samples(data["samples"])


def validate_reading(topic: Topic, payload: bytes) -> Reading:
    """측정값 메시지를 검사한다. 버려야 하면 Invalid 를 낸다.

    토픽과 본문의 기기 ID · 종류 · 방은 대소문자를 무시하고 비교한다 (03-D5).
    철자가 다르면 버린다. 저장에는 토픽의 값을 쓴다.
    """
    try:
        msg = json.loads(payload, parse_constant=_reject_constant)
    except (ValueError, UnicodeDecodeError):
        raise Invalid("bad_json") from None
    if not isinstance(msg, dict):
        raise Invalid("bad_json")

    for name in ("device_id", "seq", "ts", "data"):
        if name not in msg:
            raise Invalid("missing_field")
    device_id, seq, ts, data = msg["device_id"], msg["seq"], msg["ts"], msg["data"]
    if not isinstance(device_id, str):
        raise Invalid("not_string")
    if not (isinstance(seq, int) and not isinstance(seq, bool)):
        raise Invalid("not_number")
    if not _is_number(ts):
        raise Invalid("not_number")
    for number in (seq, ts):
        if isinstance(number, int) and not INT64_MIN <= number <= INT64_MAX:
            raise Invalid("out_of_range")
    if not isinstance(data, dict):
        raise Invalid("bad_data")

    # 본문에 type · room 이 없으면 비교하지 않는다 (계약 4절의 필수 필드가 아니다)
    pairs = [(topic.device_id, device_id)]
    for field, topic_value in (("type", topic.kind), ("room", topic.room)):
        if field in msg:
            if not isinstance(msg[field], str):
                raise Invalid("topic_mismatch")
            pairs.append((topic_value, msg[field]))
    if not all(_same(a, b) for a, b in pairs):
        raise Invalid("topic_mismatch")

    _check_data(topic.kind, data)
    # ts 가 크게 어긋난 것(skew)만으로는 버리지 않는다. 시간 판정은 서버 수신 시각으로 한다.
    return Reading(topic.device_id, topic.kind, topic.room, seq, ts, data)
