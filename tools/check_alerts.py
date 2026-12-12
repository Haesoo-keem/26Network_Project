#!/usr/bin/env python3
"""경보 대조 (05 C4~C7, 07·11 에서 다시 쓴다). 앱 코드와 분리된 확인용 도구.

원본 MQTT 를 따로 구독해 CONTRACT.md 4·5절 문장대로 '정답 구간'을 계산하고 /alerts 와 비교한다.
(앱의 alerts.py · validation.py 와 따로 적어 둔다: 앱이 틀려도 여기서 잡히게)

표준 라이브러리만 쓴다. 저장소 루트에서 실행한다 (docker compose 로 mosquitto 를 부른다).

  python3 tools/check_alerts.py capture 600 raw.jsonl   # 600초 동안 원본 수신을 기록 (스택이 떠 있어야 함)
  python3 tools/check_alerts.py compare raw.jsonl       # 정답 구간과 /alerts 를 대조

환경 변수: APP_URL (기본 http://localhost:8000), VIEWER_PW (기본 viewer-pass),
           MQTT_PREFIX (기본 inu/s03bf), GRADER_PW (기본 grader-pass)
"""
import json
import math
import os
import subprocess
import sys
import time
import urllib.request

APP_URL = os.environ.get("APP_URL", "http://localhost:8000").rstrip("/")
PREFIX = os.environ.get("MQTT_PREFIX", "inu/s03bf")

RANGES = {"temperature": (-40, 85), "humidity": (0, 100), "co2": (0, 10000), "count": (0, 1000),
          "capacity": (0, 1000), "power": (0, 20000), "energy": (0, float("inf"))}
TYPE_OF = {"env": "overheat", "co2": "co2_high", "power": "overload", "occupancy": "over_capacity",
           "door": "door_open_long", "imu": "fall"}
MERGE_GAP, DOOR_LONG, BUDGET, TOLERANCE = 60.0, 120.0, 30.0, 5.0


def capture(seconds: float, out: str) -> None:
    cmd = ["docker", "compose", "exec", "-T", "mosquitto", "mosquitto_sub", "-u", "grader", "-P",
           os.environ.get("GRADER_PW", "grader-pass"), "-t", f"{PREFIX}/#", "-F", "%t|%p"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    end = time.time() + seconds
    n = 0
    with open(out, "w", encoding="utf-8") as f:
        f.write(json.dumps({"start": time.time()}) + "\n")
        import threading
        threading.Timer(seconds, p.terminate).start()
        for line in p.stdout:
            f.write(json.dumps({"t": time.time(), "line": line.rstrip("\n")}, ensure_ascii=False) + "\n")
            n += 1
            if time.time() > end:
                break
    p.terminate()
    print(f"{n}건 기록 → {out}")


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def valid(kind: str, m) -> bool:
    if not isinstance(m, dict) or not all(k in m for k in ("device_id", "seq", "ts", "data")):
        return False
    d = m["data"]
    if not isinstance(d, dict) or not _num(m["seq"]) or not _num(m["ts"]):
        return False
    if kind == "door":
        return d.get("state") in ("open", "closed")
    if kind == "vent":
        return d.get("state") in ("on", "off")
    if kind == "imu":
        s = d.get("samples")
        return (isinstance(s, list) and len(s) > 0 and all(
            isinstance(r, list) and len(r) >= 6 and all(_num(x) for x in r)
            and all(abs(x) <= 16 for x in r[:3]) and all(abs(x) <= 2000 for x in r[3:6]) for r in s))
    if not d:
        return False
    for k, v in d.items():
        if k in RANGES and not (_num(v) and RANGES[k][0] <= v <= RANGES[k][1]):
            return False
    return True


def hit(kind: str, d: dict) -> bool:
    try:
        if kind == "env":
            return d["temperature"] >= 30.0
        if kind == "co2":
            return d["co2"] >= 2500
        if kind == "power":
            return d["power"] >= 600
        if kind == "occupancy":
            return d["count"] > d["capacity"]
        if kind == "imu":
            return any(math.sqrt(r[0] ** 2 + r[1] ** 2 + r[2] ** 2) >= 2.5 for r in d["samples"])
    except (KeyError, TypeError, IndexError):
        pass
    return False


def load(path: str):
    rows = [json.loads(x) for x in open(path, encoding="utf-8")]
    start, ev, seen = rows[0]["start"], [], set()
    for r in rows[1:]:
        topic, _, payload = r["line"].partition("|")
        parts = topic[len(PREFIX) + 1:].split("/")
        if len(parts) != 3:                      # status · ack · cmd 는 제외
            continue
        kind = parts[1]
        try:
            m = json.loads(payload)
        except ValueError:
            continue
        if not valid(kind, m) or kind not in TYPE_OF:
            continue
        key = (m["device_id"], m["seq"])
        if key in seen:                          # 같은 메시지를 두 번 받아도 한 번으로
            continue
        seen.add(key)
        ev.append((r["t"], m["device_id"], kind, m["data"]))
    return start, ev


def episodes(ev, t_end):
    out, state, door, first = [], {}, {}, {}
    for t, did, kind, d in ev:
        first.setdefault(did, (t, kind != "door" and hit(kind, d)))
        if kind == "door":
            if d["state"] == "open":
                door.setdefault(did, t)
            else:
                t0 = door.pop(did, None)
                if t0 is not None and t - t0 >= DOOR_LONG:
                    out.append({"device_id": did, "type": "door_open_long", "start": t0 + DOOR_LONG, "end": t})
            continue
        cur = state.get(did)
        if hit(kind, d):
            if cur is None:
                state[did] = {"device_id": did, "type": TYPE_OF[kind], "start": t, "end": t}
            else:
                cur["end"] = t
        elif cur is not None:
            cur["end"] = t
            out.append(cur)
            state.pop(did)
    out += list(state.values())
    out += [{"device_id": d, "type": "door_open_long", "start": t0 + DOOR_LONG, "end": t_end}
            for d, t0 in door.items() if t_end - t0 >= DOOR_LONG]
    out.sort(key=lambda e: (e["device_id"], e["type"], e["start"]))
    merged = []
    for e in out:
        p = merged[-1] if merged else None
        if p and p["device_id"] == e["device_id"] and p["type"] == e["type"] and e["start"] - p["end"] <= MERGE_GAP:
            p["end"] = max(p["end"], e["end"])
        else:
            merged.append(dict(e))
    for e in merged:   # 캡처 시작 때 이미 조건이 참이던 기기는 시작을 알 수 없다
        f = first[e["device_id"]]
        e["unknown_start"] = abs(e["start"] - f[0]) < 1e-6 and f[1]
    return sorted(merged, key=lambda e: e["start"])


def api(path: str, body=None, token=None):
    req = urllib.request.Request(APP_URL + path, data=json.dumps(body).encode() if body else None,
                                 headers={"Content-Type": "application/json",
                                          **({"Authorization": f"Bearer {token}"} if token else {})})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def compare(path: str) -> int:
    start, ev = load(path)
    t_end = max(t for t, *_ in ev)
    eps = episodes(ev, t_end)
    token = api("/api/v1/auth/login", {"username": "viewer", "password": os.environ.get("VIEWER_PW", "viewer-pass")})["access_token"]
    got = [a for a in api("/api/v1/alerts", token=token)["items"] if a["created_at"] / 1000 >= start - 1]
    bad = 0
    used = set()
    print(f"정답 구간 {len(eps)}개, 앱 경보 {len(got)}건")
    for e in eps:
        match = [a for a in got if a["device_id"] == e["device_id"] and a["type"] == e["type"]
                 and e["start"] - TOLERANCE <= a["started_at"] / 1000 <= e["end"] + TOLERANCE]
        used.update(a["alert_id"] for a in match)
        label = f'{e["type"]:<14} {e["device_id"]:<13} 시작 +{e["start"] - start:6.1f}s 길이 {e["end"] - e["start"]:6.1f}s'
        if e["unknown_start"]:
            print(f"  (참고) {label} — 캡처 시작 전부터 조건이 참이라 건너뜀")
            continue
        late = [a["created_at"] / 1000 - e["start"] for a in match]
        if not match:
            bad += 1; print(f"  [놓침]   {label}")
        elif len(match) > 1:
            bad += 1; print(f"  [중복 {len(match)}건] {label}")
        elif late[0] > BUDGET:
            bad += 1; print(f"  [늦음 {late[0]:.1f}s] {label}")
        else:
            print(f"  [맞음]   {label} → 경보 {match[0]['alert_id']} ({late[0]:+.1f}s)")
    for a in got:
        if a["alert_id"] not in used:
            bad += 1
            print(f"  [오경보] {a['type']} {a['device_id']} 시작 +{a['started_at'] / 1000 - start:.1f}s  {a['message']}")
    print("결과:", "이상 없음" if not bad else f"문제 {bad}건")
    return 1 if bad else 0


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "capture":
        capture(float(sys.argv[2]), sys.argv[3])
    elif len(sys.argv) == 3 and sys.argv[1] == "compare":
        sys.exit(compare(sys.argv[2]))
    else:
        print(__doc__)
        sys.exit(2)
