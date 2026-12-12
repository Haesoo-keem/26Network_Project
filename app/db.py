"""SQLite 저장소 (02-D1: WAL 모드, 앱 볼륨에 둔다).

중복 판정은 readings 의 기본 키 (device_id, seq) 한 곳에서 한다 (03-D1).
쓰기는 수집 작업 하나만 하고, 읽기는 요청을 처리하는 스레드마다 연결을 따로 연다.
"""
import json
import sqlite3
import threading
from pathlib import Path

RETENTION_MS = 24 * 60 * 60 * 1000  # 03-D4: 서버가 받은 지 24시간이 지나면 삭제

SCHEMA = """
CREATE TABLE IF NOT EXISTS readings (
    device_id   TEXT    NOT NULL,
    seq         INTEGER NOT NULL,
    ts          NUMERIC NOT NULL,
    received_at INTEGER NOT NULL,
    data        TEXT    NOT NULL,
    PRIMARY KEY (device_id, seq)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS readings_received ON readings (received_at);
CREATE INDEX IF NOT EXISTS readings_device_received ON readings (device_id, received_at);

CREATE TABLE IF NOT EXISTS devices (
    device_id         TEXT PRIMARY KEY,
    type              TEXT NOT NULL,
    room              TEXT NOT NULL,
    last_seen         INTEGER,
    status            TEXT,
    status_at         INTEGER
);

CREATE TABLE IF NOT EXISTS alerts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    type        TEXT    NOT NULL,
    device_id   TEXT    NOT NULL,
    room        TEXT    NOT NULL,
    started_at  INTEGER NOT NULL,
    created_at  INTEGER NOT NULL,
    message     TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS alerts_created ON alerts (created_at);

-- 05-D2: 재시작해도 같은 구간에 경보가 또 나가지 않게 구간 상태를 저장한다
CREATE TABLE IF NOT EXISTS alert_state (
    device_id      TEXT PRIMARY KEY,
    active         INTEGER NOT NULL DEFAULT 0,
    end_ms         INTEGER,
    door_open_at   INTEGER,
    door_alerted   INTEGER NOT NULL DEFAULT 0
);

-- 08: 명령 이력. result 가 NULL 이면 결과를 기다리는 중 (또는 그 중에 앱이 끝남)
CREATE TABLE IF NOT EXISTS commands (
    cmd_id       TEXT PRIMARY KEY,
    device_id    TEXT    NOT NULL,
    action       TEXT    NOT NULL,
    username     TEXT    NOT NULL,
    idem_key     TEXT,
    requested_at INTEGER NOT NULL,
    result       TEXT,
    state        TEXT,
    done_at      INTEGER
);
CREATE INDEX IF NOT EXISTS commands_key ON commands (idem_key, requested_at);
"""


class Database:
    def __init__(self, path: str):
        self.path = path
        self._local = threading.local()
        self._write_lock = threading.Lock()
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self._write_lock:
            conn = self._conn()
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=10, isolation_level=None)
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=10000")
            self._local.conn = conn
        return conn

    # ---- 쓰기 (수집 작업에서 부른다) ----

    def write_batch(self, readings: list[dict], statuses: list[dict]) -> list[dict]:
        """측정값과 연결 상태를 한 트랜잭션으로 쓴다. 새로 저장된 측정값만 돌려준다.

        readings 항목: device_id, type, room, seq, ts, received_at, data
        statuses 항목: device_id, type, room, status, received_at
        """
        stored = []
        with self._write_lock:
            conn = self._conn()
            conn.execute("BEGIN")
            try:
                for r in readings:
                    cur = conn.execute(
                        "INSERT OR IGNORE INTO readings (device_id, seq, ts, received_at, data) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (r["device_id"], r["seq"], r["ts"], r["received_at"],
                         json.dumps(r["data"], ensure_ascii=False, separators=(",", ":"))),
                    )
                    if cur.rowcount == 1:  # 0 이면 이미 있는 (device_id, seq) = 중복
                        stored.append(r)
                    # 04-D2: 검증을 통과한 측정값은 중복이어도 '살아 있다'는 신호로 센다
                    self._touch_device(conn, r)
                    conn.execute(
                        "UPDATE devices SET last_seen = MAX(COALESCE(last_seen, 0), ?) "
                        "WHERE device_id = ?",
                        (r["received_at"], r["device_id"]),
                    )
                for s in statuses:
                    self._touch_device(conn, s)
                    conn.execute(
                        "UPDATE devices SET status = ?, status_at = ? WHERE device_id = ?",
                        (s["status"], s["received_at"], s["device_id"]),
                    )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        return stored

    @staticmethod
    def _touch_device(conn: sqlite3.Connection, m: dict) -> None:
        # 방은 받은 토픽에서 읽은 값이다. 코드에 방 이름을 적지 않는다.
        # 04: 대소문자만 다른 값(topic-typo 의 R405)은 기존 값을 바꾸지 않는다.
        # 둘 다 같은 글자이면 소문자 쪽을 남기고, 글자가 실제로 다르면 새 값을 반영한다.
        conn.execute(
            "INSERT INTO devices (device_id, type, room) VALUES (?, ?, ?) "
            "ON CONFLICT (device_id) DO UPDATE SET "
            "type = CASE WHEN lower(devices.type) = lower(excluded.type) "
            "            THEN CASE WHEN excluded.type = lower(excluded.type) THEN excluded.type ELSE devices.type END "
            "            ELSE excluded.type END, "
            "room = CASE WHEN lower(devices.room) = lower(excluded.room) "
            "            THEN CASE WHEN excluded.room = lower(excluded.room) THEN excluded.room ELSE devices.room END "
            "            ELSE excluded.room END",
            (m["device_id"], m["type"], m["room"]),
        )

    def delete_older_than(self, cutoff_ms: int) -> int:
        """received_at 이 cutoff_ms 보다 이른 측정값을 지우고 지운 개수를 돌려준다.

        경보도 같은 규칙으로 지운다 (05-D4: created_at 기준 24시간).
        """
        with self._write_lock:
            conn = self._conn()
            cur = conn.execute("DELETE FROM readings WHERE received_at < ?", (cutoff_ms,))
            conn.execute("DELETE FROM alerts WHERE created_at < ?", (cutoff_ms,))
            conn.execute("DELETE FROM commands WHERE requested_at < ?", (cutoff_ms,))
            return cur.rowcount

    def save_alerts(self, alerts: list[dict], states: list[dict]) -> list[dict]:
        """새 경보와 바뀐 구간 상태를 한 트랜잭션으로 쓴다. 저장된 경보(alert_id · room 포함)를 돌려준다.

        alerts 항목: type, device_id, started_at, created_at, message
        states 항목: device_id, active, end_ms, door_open_at, door_alerted
        """
        saved = []
        with self._write_lock:
            conn = self._conn()
            conn.execute("BEGIN")
            try:
                for a in alerts:
                    cur = conn.execute(
                        "INSERT INTO alerts (type, device_id, room, started_at, created_at, message) "
                        "VALUES (?, ?, COALESCE((SELECT room FROM devices WHERE device_id = ?), ''), ?, ?, ?)",
                        (a["type"], a["device_id"], a["device_id"], a["started_at"], a["created_at"], a["message"]),
                    )
                    saved.append(self._alert_row(conn, cur.lastrowid))
                for st in states:
                    conn.execute(
                        "INSERT INTO alert_state (device_id, active, end_ms, door_open_at, door_alerted) "
                        "VALUES (?, ?, ?, ?, ?) ON CONFLICT (device_id) DO UPDATE SET "
                        "active = excluded.active, end_ms = excluded.end_ms, "
                        "door_open_at = excluded.door_open_at, door_alerted = excluded.door_alerted",
                        (st["device_id"], int(st["active"]), st["end_ms"], st["door_open_at"], int(st["door_alerted"])),
                    )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        return saved

    @staticmethod
    def _alert_row(conn: sqlite3.Connection, row_id: int) -> dict:
        r = conn.execute(
            "SELECT id, type, device_id, room, started_at, created_at, message FROM alerts WHERE id = ?",
            (row_id,)).fetchone()
        return {"alert_id": f"a-{r[0]}", "type": r[1], "device_id": r[2], "room": r[3],
                "started_at": r[4], "created_at": r[5], "message": r[6]}

    def alert_states(self) -> list[dict]:
        rows = self._conn().execute(
            "SELECT device_id, active, end_ms, door_open_at, door_alerted FROM alert_state").fetchall()
        return [{"device_id": r[0], "active": bool(r[1]), "end_ms": r[2], "door_open_at": r[3],
                 "door_alerted": bool(r[4])} for r in rows]

    def alerts(self, frm: int | None, to: int | None) -> list[dict]:
        sql = "SELECT id FROM alerts WHERE 1=1"
        args: list = []
        if frm is not None:
            sql += " AND created_at >= ?"
            args.append(frm)
        if to is not None:
            sql += " AND created_at <= ?"
            args.append(to)
        sql += " ORDER BY created_at, id"
        conn = self._conn()
        return [self._alert_row(conn, r[0]) for r in conn.execute(sql, args).fetchall()]

    # ---- 명령 (08) ----

    def add_command(self, cmd_id: str, device_id: str, action: str, username: str,
                    idem_key: str | None, requested_at: int) -> None:
        with self._write_lock:
            self._conn().execute(
                "INSERT INTO commands (cmd_id, device_id, action, username, idem_key, requested_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (cmd_id, device_id, action, username, idem_key, requested_at))

    def finish_command(self, cmd_id: str, result: str, state: str | None, done_at: int) -> None:
        with self._write_lock:
            self._conn().execute(
                "UPDATE commands SET result = ?, state = ?, done_at = ? WHERE cmd_id = ?",
                (result, state, done_at, cmd_id))

    def command_by_key(self, idem_key: str, since: int) -> dict | None:
        """이 키로 처리한 가장 최근 명령. 끝난 지(결과가 없으면 요청한 지) since 이후인 것만."""
        r = self._conn().execute(
            "SELECT cmd_id, device_id, result, state FROM commands "
            "WHERE idem_key = ? AND COALESCE(done_at, requested_at) >= ? "
            "ORDER BY requested_at DESC LIMIT 1", (idem_key, since)).fetchone()
        return None if r is None else dict(zip(("cmd_id", "device_id", "result", "state"), r))

    def last_state(self, device_id: str, since: int | None = None) -> str | None:
        """가장 최근에 받은 측정값의 data.state. since 가 있으면 그 시각 이후에 받은 것만."""
        r = self._conn().execute(
            "SELECT data FROM readings WHERE device_id = ? AND received_at >= ? "
            "ORDER BY received_at DESC, seq DESC LIMIT 1",
            (device_id, since or 0)).fetchone()
        return None if r is None else json.loads(r[0]).get("state")

    # ---- 읽기 ----

    def device(self, device_id: str) -> dict | None:
        r = self._conn().execute(
            "SELECT device_id, type, room FROM devices WHERE device_id = ?", (device_id,)).fetchone()
        return None if r is None else dict(zip(("device_id", "type", "room"), r))

    def device_exists(self, device_id: str) -> bool:
        row = self._conn().execute("SELECT 1 FROM devices WHERE device_id = ?", (device_id,)).fetchone()
        return row is not None

    def devices(self) -> list[dict]:
        """모든 기기의 저장된 값 (판정 전). 기기 ID 순."""
        rows = self._conn().execute(
            "SELECT device_id, type, room, last_seen, status, status_at FROM devices ORDER BY device_id"
        ).fetchall()
        keys = ("device_id", "type", "room", "last_seen", "status", "status_at")
        return [dict(zip(keys, r)) for r in rows]

    def readings(self, device_id: str, after_seq: int | None, frm: int | None, to: int | None,
                 limit: int) -> list[dict]:
        """seq 오름차순으로 최대 limit 건. after_seq 보다 큰 seq 만."""
        sql = "SELECT seq, ts, received_at, data FROM readings WHERE device_id = ?"
        args: list = [device_id]
        if after_seq is not None:
            sql += " AND seq > ?"
            args.append(after_seq)
        if frm is not None:
            sql += " AND received_at >= ?"
            args.append(frm)
        if to is not None:
            sql += " AND received_at <= ?"
            args.append(to)
        sql += " ORDER BY seq LIMIT ?"
        args.append(limit)
        rows = self._conn().execute(sql, args).fetchall()
        return [
            {"device_id": device_id, "seq": seq, "ts": ts, "received_at": received_at,
             "data": json.loads(data)}
            for seq, ts, received_at, data in rows
        ]


_db: Database | None = None
_db_lock = threading.Lock()


def get_db() -> Database:
    """설정의 DB_PATH 로 연 저장소 (처음 부를 때 연다)."""
    global _db
    with _db_lock:
        if _db is None:
            from config import settings
            _db = Database(settings.db_path)
        return _db
