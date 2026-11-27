"""hands' own durable state (SQLite): incidents, the idempotency table, the
circuit-breaker history, the green ledger and the kill flag."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path


class Store:
    def __init__(self, path: Path | str):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS incidents (id TEXT PRIMARY KEY, state TEXT, opened REAL, closed REAL, data TEXT);
            CREATE TABLE IF NOT EXISTS actions (idem TEXT PRIMARY KEY, incident_id TEXT, action TEXT, target TEXT,
                                                ts REAL, status TEXT, result TEXT);
            CREATE TABLE IF NOT EXISTS ledger (release TEXT PRIMARY KEY, color TEXT, healthy_since REAL,
                                               last_seen REAL, healthy_s REAL);
            CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
        """)

    def _x(self, sql: str, args=()):
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    # key/value
    def get(self, key: str, default=None):
        r = self._x("SELECT value FROM kv WHERE key = ?", (key,))
        return json.loads(r[0][0]) if r else default

    def set(self, key: str, value):
        self._x("INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, json.dumps(value)))

    # incidents
    def save_incident(self, inc: dict):
        self._x("INSERT INTO incidents (id, state, opened, closed, data) VALUES (?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET state = excluded.state, closed = excluded.closed, data = excluded.data",
                (inc["id"], inc["state"], inc["opened"], inc.get("closed"), json.dumps(inc, default=str)))

    def incidents(self) -> list[dict]:
        return [json.loads(r[0]) for r in self._x("SELECT data FROM incidents ORDER BY opened")]

    # idempotency + breaker history
    def action_get(self, idem: str) -> dict | None:
        r = self._x("SELECT status, result, ts FROM actions WHERE idem = ?", (idem,))
        return {"status": r[0][0], "result": json.loads(r[0][1] or "null"), "ts": r[0][2]} if r else None

    def action_put(self, idem: str, incident_id: str, action: str, target: str, status: str, result=None):
        self._x("INSERT INTO actions (idem, incident_id, action, target, ts, status, result) VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(idem) DO UPDATE SET status = excluded.status, result = excluded.result",
                (idem, incident_id, action, target, time.time(), status, json.dumps(result, default=str)))

    def action_count(self, action: str, target: str, incident_id: str | None = None, since: float = 0.0) -> int:
        sql = "SELECT COUNT(*) FROM actions WHERE action = ? AND target = ? AND status IN ('committed','armed') AND ts >= ?"
        args = [action, target, since]
        if incident_id:
            sql += " AND incident_id = ?"
            args.append(incident_id)
        return self._x(sql, args)[0][0]

    # green ledger
    def ledger_observe(self, release: str, color: str, healthy: bool, now: float | None = None):
        now = now or time.time()
        r = self._x("SELECT healthy_since, last_seen, healthy_s FROM ledger WHERE release = ?", (release,))
        if not healthy:
            if r:
                self._x("UPDATE ledger SET healthy_since = NULL, last_seen = ? WHERE release = ?", (now, release))
            return
        if not r:
            self._x("INSERT INTO ledger VALUES (?,?,?,?,0)", (release, color, now, now))
        elif r[0][0] is None or now - r[0][1] > 30:  # streak broken or observation gap
            self._x("UPDATE ledger SET healthy_since = ?, last_seen = ?, color = ? WHERE release = ?",
                    (now, now, color, release))
        else:
            best = max(r[0][2] or 0, now - r[0][0])
            self._x("UPDATE ledger SET last_seen = ?, healthy_s = ?, color = ? WHERE release = ?",
                    (now, best, color, release))

    def ledger(self) -> dict:
        return {r[0]: {"release": r[0], "color": r[1], "healthy_s": round(r[2] or 0, 1), "last_seen": r[3]}
                for r in self._x("SELECT release, color, healthy_s, last_seen FROM ledger")}
