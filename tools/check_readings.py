#!/usr/bin/env python3
"""저장률 · 중복 · 값 범위 확인 (03 C2·C3·C5, 07·11 에서 다시 쓴다). 앱 코드와 분리된 확인용 도구.

표준 라이브러리만 쓴다. 저장소 루트에서 실행한다 (docker compose 로 sim 을 부른다).

  python3 tools/check_readings.py snap A.json          # 시작 시점 seq 기록 (simctl list --json)
  python3 tools/check_readings.py snap B.json          # 끝 시점 seq 기록 → 15초 기다린 뒤
  python3 tools/check_readings.py rate A.json B.json   # 기기별 저장률 = (A<seq≤B 저장 수) / (B−A)
  python3 tools/check_readings.py check                # 전 기기: 중복 seq · 정렬 · 범위 밖 값

환경 변수: APP_URL (기본 http://localhost:8000), VIEWER_PW (기본 viewer-pass)
"""
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

APP_URL = os.environ.get("APP_URL", "http://localhost:8000").rstrip("/")

# CONTRACT.md 4절 (앱의 validation.py 와 따로 적어 둔다: 앱이 틀려도 여기서 잡히게)
RANGES = {"temperature": (-40, 85), "humidity": (0, 100), "co2": (0, 10000), "count": (0, 1000),
          "capacity": (0, 1000), "power": (0, 20000), "energy": (0, float("inf"))}
STATES = {"door": {"open", "closed"}, "vent": {"on", "off"}}


def sim_devices() -> list[dict]:
    out = subprocess.run(["docker", "compose", "exec", "-T", "sim", "simctl", "list", "--json"],
                         check=True, capture_output=True, text=True).stdout
    return json.loads(out)


def api(path: str, token: str | None = None, body: dict | None = None):
    req = urllib.request.Request(APP_URL + path, data=json.dumps(body).encode() if body else None,
                                 headers={"Content-Type": "application/json",
                                          **({"Authorization": f"Bearer {token}"} if token else {})})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def login() -> str:
    pw = os.environ.get("VIEWER_PW", "viewer-pass")
    return api("/api/v1/auth/login", body={"username": "viewer", "password": pw})["access_token"]


def all_readings(token: str, device_id: str) -> list[dict]:
    items, cursor = [], None
    while True:
        q = {"device_id": device_id, "limit": 10000, **({"cursor": cursor} if cursor else {})}
        try:
            body = api("/api/v1/readings?" + urllib.parse.urlencode(q), token)
        except urllib.error.HTTPError as e:
            if e.code == 404:  # 아직 한 건도 저장되지 않은 기기
                return []
            raise
        items += body["items"]
        cursor = body["next"]
        if cursor is None:
            return items


def bad_values(kind: str, data: dict) -> list[str]:
    bad = []
    for k, v in data.items():
        if k in RANGES:
            lo, hi = RANGES[k]
            if not (isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi):
                bad.append(f"{k}={v!r}")
    if kind in STATES and data.get("state") not in STATES[kind]:
        bad.append(f"state={data.get('state')!r}")
    if kind == "imu":
        s = data.get("samples")
        if not (isinstance(s, list) and s and all(isinstance(x, list) and len(x) == 6
                                                   and all(abs(v) <= 16 for v in x[:3])
                                                   and all(abs(v) <= 2000 for v in x[3:]) for x in s)):
            bad.append("samples")
    return bad


def cmd_snap(path: str) -> None:
    devs = sim_devices()
    with open(path, "w") as f:
        json.dump({d["device_id"]: {"seq": d["seq"], "type": d["device_id"].rsplit("-", 1)[0]}
                   for d in devs}, f, indent=1)
    print(f"{len(devs)}대 기록 → {path}")


def cmd_rate(a_path: str, b_path: str) -> int:
    a, b = json.load(open(a_path)), json.load(open(b_path))
    token = login()
    rates = []
    print(f"{'device':12s} {'A':>6s} {'B':>6s} {'기대':>6s} {'저장':>6s} {'저장률':>8s}")
    for dev in sorted(b):
        lo, hi = a.get(dev, {"seq": 0})["seq"], b[dev]["seq"]
        expected = hi - lo
        if expected <= 0:
            print(f"{dev:12s} {lo:6d} {hi:6d} {expected:6d}      -  (구간에 보낸 것 없음, 제외)")
            continue
        got = {r["seq"] for r in all_readings(token, dev) if lo < r["seq"] <= hi}
        rate = len(got) / expected
        rates.append(rate)
        print(f"{dev:12s} {lo:6d} {hi:6d} {expected:6d} {len(got):6d} {rate:8.2%}")
    avg = sum(rates) / len(rates) if rates else 0
    print(f"평균 저장률 {avg:.2%} ({len(rates)}대) — 기준 99%")
    return 0 if avg >= 0.99 else 1


def cmd_check() -> int:
    token = login()
    problems = 0
    for d in sim_devices():
        dev = d["device_id"]
        kind = dev.rsplit("-", 1)[0]
        items = all_readings(token, dev)
        seqs = [r["seq"] for r in items]
        dups = len(seqs) - len(set(seqs))
        ordered = seqs == sorted(seqs)
        bad = [(r["seq"], b) for r in items if (b := bad_values(kind, r["data"]))]
        ok = dups == 0 and ordered and not bad
        problems += not ok
        print(f"{dev:12s} {len(items):6d}건  중복 {dups}  정렬 {'OK' if ordered else 'X'}  "
              f"범위 밖 {len(bad)}{'  ' + str(bad[:3]) if bad else ''}")
    print("문제 없음" if not problems else f"문제 있는 기기 {problems}대")
    return 1 if problems else 0


def main() -> int:
    args = sys.argv[1:]
    if args[:1] == ["snap"] and len(args) == 2:
        cmd_snap(args[1])
        return 0
    if args[:1] == ["rate"] and len(args) == 3:
        return cmd_rate(args[1], args[2])
    if args == ["check"]:
        return cmd_check()
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
