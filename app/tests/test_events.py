"""06: SSE 브로드캐스터 · /events 인증과 형식 · 접근 로그의 토큰 가리기."""
import asyncio
import json
import logging

import pytest
from fastapi.testclient import TestClient

import events
from events import Broadcaster
from main import HideTokenFilter, app


def reading(seq, device="co2-01", kind="co2", data=None):
    return {"device_id": device, "type": kind, "room": "r405", "seq": seq, "ts": 1795436052379 + seq,
            "received_at": 5, "data": data or {"co2": 800 + seq}}


def parse(text):
    """SSE 한 덩어리 → (id, event, data)"""
    fields = dict(line.split(": ", 1) for line in text.strip("\n").split("\n"))
    return int(fields["id"]), fields["event"], json.loads(fields["data"])


async def take(b, sub, missed, n):
    out = []
    async for text in b.stream(sub, missed):
        if text.startswith(":"):
            continue
        out.append(text)
        if len(out) == n:
            break
    return out


# ---- 형식 ----

def test_event_format_ends_with_blank_line_and_has_contract_fields():
    async def go():
        b = Broadcaster()
        sub, missed = b.subscribe(None)
        b.publish_readings([reading(1)])
        return await take(b, sub, missed, 1)
    [text] = asyncio.run(go())
    assert text.endswith("\n\n")
    assert text.startswith("id: 1\nevent: reading\ndata: ")
    _, ev, data = parse(text)
    assert ev == "reading"
    assert data == {"device_id": "co2-01", "seq": 1, "ts": 1795436052380, "data": {"co2": 801}}  # ts 원본 그대로


def test_alert_and_status_events():
    async def go():
        b = Broadcaster()
        sub, missed = b.subscribe(None)
        b.publish("alert", {"alert_id": "a-1", "type": "co2_high", "device_id": "co2-01", "room": "r405",
                            "started_at": 1, "created_at": 2, "message": "CO2 2731ppm"})
        b.publish("status", {"device_id": "co2-01", "status": "stale"})
        return await take(b, sub, missed, 2)
    a, s = asyncio.run(go())
    assert parse(a)[1:] == ("alert", {"alert_id": "a-1", "type": "co2_high", "device_id": "co2-01",
                                       "room": "r405", "started_at": 1, "created_at": 2, "message": "CO2 2731ppm"})
    assert parse(s)[1:] == ("status", {"device_id": "co2-01", "status": "stale"})


def test_imu_readings_are_not_sent():
    async def go():
        b = Broadcaster()
        sub, missed = b.subscribe(None)
        b.publish_readings([reading(1, "imu-01", "imu", {"samples": [[0, 0, 1, 0, 0, 0]]}), reading(2)])
        return await take(b, sub, missed, 1)
    [text] = asyncio.run(go())
    assert parse(text)[2]["device_id"] == "co2-01"


def test_ping_comment_when_idle(monkeypatch):
    monkeypatch.setattr(events, "PING_SECONDS", 0.05)

    async def go():
        b = Broadcaster()
        sub, missed = b.subscribe(None)
        seen = []
        async for text in b.stream(sub, missed):
            seen.append(text)
            if len(seen) == 3:
                break
        return seen
    assert asyncio.run(go()) == [": connected\n\n", ": ping\n\n", ": ping\n\n"]


# ---- 이어받기 (K9) ----

def test_replay_after_last_event_id_in_id_order():
    async def go():
        b = Broadcaster()
        b.publish_readings([reading(1)])                       # id 1
        b.publish("alert", {"alert_id": "a-1"})                # id 2
        b.publish_readings([reading(2), reading(3)])           # id 3, 4
        b.publish("status", {"device_id": "x", "status": "offline"})  # id 5
        sub, missed = b.subscribe(2)
        return await take(b, sub, missed, 3)
    got = asyncio.run(go())
    assert [parse(t)[0] for t in got] == [3, 4, 5]


def test_replay_has_no_gap_or_duplicate_with_live_events():
    async def go():
        b = Broadcaster()
        b.publish_readings([reading(1), reading(2)])
        sub, missed = b.subscribe(1)
        b.publish_readings([reading(3)])                       # 등록 뒤에 발행된 것은 큐로 온다
        return await take(b, sub, missed, 2)
    assert [parse(t)[0] for t in asyncio.run(go())] == [2, 3]


def test_alerts_survive_a_reading_flood(monkeypatch):
    monkeypatch.setattr(events, "KEEP_READINGS", 3)
    b = Broadcaster()
    b._readings = events.deque(maxlen=3)
    b.publish("alert", {"alert_id": "a-1"})                    # id 1
    b.publish_readings([reading(i) for i in range(1, 50)])     # 보관함이 넘쳐도
    _, missed = b.subscribe(0)
    ids = [parse(t)[0] for t in missed]
    assert 1 in ids and len([i for i in ids if i != 1]) == 3


def test_without_last_event_id_nothing_is_replayed():
    b = Broadcaster()
    b.publish_readings([reading(1)])
    assert b.subscribe(None)[1] == []


# ---- 느린 구독자 · 정리 ----

def test_slow_subscriber_is_dropped_and_others_keep_receiving(monkeypatch):
    monkeypatch.setattr(events, "QUEUE_MAX", 3)

    async def go():
        b = Broadcaster()
        slow, m1 = b.subscribe(None)
        fast, m2 = b.subscribe(None)
        got_fast = []

        async def consume():
            async for text in b.stream(fast, m2):
                if not text.startswith(":"):
                    got_fast.append(parse(text)[0])
                if len(got_fast) == 10:
                    return
        task = asyncio.create_task(consume())
        for i in range(10):
            b.publish_readings([reading(i)])
            await asyncio.sleep(0)                             # 빠른 쪽은 그때그때 읽는다
        await task
        slow_items = [t async for t in b.stream(slow, m1)]     # 끊긴 구독자의 스트림은 끝난다
        return got_fast, slow.dropped, slow_items, b
    got_fast, dropped, slow_items, b = asyncio.run(go())
    assert got_fast == list(range(1, 11)) and dropped is True
    assert slow_items == [": connected\n\n"]
    assert not b.subscribers


def test_unsubscribe_when_stream_ends_and_on_close():
    async def go():
        b = Broadcaster()
        subs = [b.subscribe(None) for _ in range(5)]
        assert len(b.subscribers) == 5
        b.close()
        for sub, missed in subs:
            async for _ in b.stream(sub, missed):
                pass
        late, m = b.subscribe(None)                            # 닫힌 뒤 들어온 연결도 바로 끝난다
        done = [t async for t in b.stream(late, m)]
        return len(b.subscribers), done
    n, done = asyncio.run(go())
    assert n == 0 and done == [": connected\n\n"]


def test_generator_removes_subscriber_when_cancelled():
    async def go():
        b = Broadcaster()
        sub, missed = b.subscribe(None)

        async def consume():
            async for _ in b.stream(sub, missed):
                pass
        task = asyncio.create_task(consume())
        await asyncio.sleep(0.01)
        assert len(b.subscribers) == 1
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return len(b.subscribers)
    assert asyncio.run(go()) == 0


# ---- /events ----

client = TestClient(app)


def login(role="viewer"):
    r = client.post("/api/v1/auth/login", json={"username": role, "password": f"{role}-test-pw"})
    return r.json()["access_token"]


def test_events_requires_valid_token_in_query():
    assert client.get("/api/v1/events").status_code == 401
    assert client.get("/api/v1/events", params={"token": ""}).status_code == 401
    assert client.get("/api/v1/events", params={"token": "a.b.c"}).status_code == 401
    # 헤더만으로는 인증되지 않는다 (SSE 는 ?token= 으로만)
    assert client.get("/api/v1/events", headers={"Authorization": f"Bearer {login()}"}).status_code == 401


@pytest.mark.parametrize("role", ["viewer", "manager"])
def test_events_stream_headers_and_replay(monkeypatch, role):
    b = Broadcaster()
    b.publish_readings([reading(1), reading(2)])
    b.close()                                                  # 열린 채로 두면 시험이 끝나지 않는다
    monkeypatch.setattr(events, "broadcaster", b)
    r = client.get("/api/v1/events", params={"token": login(role)}, headers={"Last-Event-ID": "1"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"] == "no-cache"
    chunks = [c for c in r.text.split("\n\n") if c and not c.startswith(":")]
    assert [parse(c + "\n\n")[0] for c in chunks] == [2]


def test_bad_last_event_id_is_ignored(monkeypatch):
    b = Broadcaster()
    b.publish_readings([reading(1)])
    b.close()
    monkeypatch.setattr(events, "broadcaster", b)
    r = client.get("/api/v1/events", params={"token": login()}, headers={"Last-Event-ID": "abc"})
    assert r.status_code == 200 and "event: reading" not in r.text


# ---- 접근 로그 (K6) ----

def make_record(path):
    return logging.LogRecord("uvicorn.access", logging.INFO, "", 0,
                             '%s - "%s %s HTTP/%s" %d', ("1.2.3.4:5", "GET", path, "1.1", 200), None)


def test_access_log_hides_token_value():
    rec = make_record("/api/v1/events?token=eyJhbGciOi.secret.sig&x=1")
    assert HideTokenFilter().filter(rec) is True
    line = rec.getMessage()
    assert "eyJhbGciOi" not in line and "secret" not in line
    assert "token=***&x=1" in line


def test_access_log_without_token_is_unchanged():
    rec = make_record("/api/v1/devices?limit=5")
    HideTokenFilter().filter(rec)
    assert "/api/v1/devices?limit=5" in rec.getMessage()
