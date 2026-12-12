#!/usr/bin/env python3
"""SSE 지연 · 형식 · 이벤트 종류 확인 (06 C2~C7, 07·11 에서 다시 쓴다). 앱 코드와 분리된 확인용 도구.

표준 라이브러리만 쓴다. 지연 = (이 스크립트가 받은 시각) − (reading 의 ts). 시뮬레이터와 같은 컴퓨터의
시계를 쓰므로 그대로 비교할 수 있다. skew 고장 중에는 ts 가 일부러 어긋나므로 그 구간은 재지 않는다.

  python3 tools/check_sse.py 180                  # 180초 동안 읽고 요약
  python3 tools/check_sse.py 60 --last-id 120     # Last-Event-ID 헤더를 붙여 이어받기 확인

환경 변수: APP_URL (기본 http://localhost:8000), VIEWER_PW (기본 viewer-pass)
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter

APP_URL = os.environ.get("APP_URL", "http://localhost:8000").rstrip("/")
# CONTRACT.md 4절 (앱의 validation.py 와 따로 적어 둔다)
RANGES = {"temperature": (-40, 85), "humidity": (0, 100), "co2": (0, 10000), "count": (0, 1000),
          "capacity": (0, 1000), "power": (0, 20000), "energy": (0, float("inf"))}


def login() -> str:
    body = json.dumps({"username": "viewer", "password": os.environ.get("VIEWER_PW", "viewer-pass")}).encode()
    req = urllib.request.Request(APP_URL + "/api/v1/auth/login", body, {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=10))["access_token"]


def pct(xs, p):
    xs = sorted(xs)
    return xs[int(p * (len(xs) - 1))] if xs else float("nan")


def main() -> int:
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 60
    last_id = sys.argv[sys.argv.index("--last-id") + 1] if "--last-id" in sys.argv else None
    headers = {"Accept": "text/event-stream", **({"Last-Event-ID": last_id} if last_id else {})}
    url = f"{APP_URL}/api/v1/events?token={urllib.parse.quote(login())}"
    t0 = time.time()
    r = urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30)
    print("HTTP", r.status, r.headers.get("Content-Type"), "| Cache-Control:", r.headers.get("Cache-Control"))
    lat, kinds, ids, bad, first = [], Counter(), [], 0, None
    ev, eid, shown = None, None, Counter()
    seen, dups, out_of_range = set(), 0, 0
    while time.time() - t0 < seconds:
        raw = r.readline()
        if not raw:
            print("서버가 연결을 닫았다")
            break
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        if line.startswith("id:"):
            eid = int(line[3:])
        elif line.startswith("event:"):
            ev = line[6:].strip()
        elif line.startswith("data:"):
            now = time.time()
            try:
                d = json.loads(line[5:])
            except ValueError:
                bad += 1
                continue
            kinds[ev] += 1
            ids.append(eid)
            if ev == "reading":
                if not {"device_id", "seq", "ts", "data"} <= set(d):
                    bad += 1
                first = first or now - t0
                if (d["device_id"], d["seq"]) in seen:
                    dups += 1
                seen.add((d["device_id"], d["seq"]))
                for k, v in d["data"].items():
                    if k in RANGES and not (isinstance(v, (int, float)) and RANGES[k][0] <= v <= RANGES[k][1]):
                        out_of_range += 1
                lat.append(now - d["ts"] / 1000)
            elif shown[ev] < 8:
                shown[ev] += 1
                print(f"  [{time.time() - t0:6.1f}s] {ev}: {line[5:].strip()[:160]}")
        elif line == "":
            ev = None
    print(f"받은 이벤트: {dict(kinds)}  (필드 오류 {bad}건, 같은 seq 중복 {dups}건, 범위 밖 값 {out_of_range}건)")
    if ids:
        print(f"id: {ids[0]} ~ {ids[-1]}, 오름차순 {all(a < b for a, b in zip(ids, ids[1:]))}")
    if lat:
        print(f"첫 reading: {first:.2f}s | 지연 p50 {pct(lat, .5):.3f}s  p95 {pct(lat, .95):.3f}s  최대 {max(lat):.3f}s  ({len(lat)}건)")
    return 0 if lat else 1


if __name__ == "__main__":
    sys.exit(main())
