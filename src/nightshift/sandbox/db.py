"""Sandbox database service: SQLite behind a simulated connection pool.

It plays the part Postgres plays on a real box. The parts that matter to an
on-call incident are real enough to diagnose:

* a hard connection limit, with sessions that can sit ``idle in transaction``
  and are only released when their owner commits or dies (no heartbeat = dead);
* a statement-stats view and a real ``EXPLAIN QUERY PLAN``;
* a read-only monitor role (``/stat/*``) separate from the app role and from
  the admin role that only the chaos injector holds.
"""
from __future__ import annotations

import itertools
import random
import sqlite3
import threading
import time

from .. import config
from ..httpkit import App, Counters, HTTPError, LogFile, require_token

MAX_CONN = 20
SESSION_DEAD_AFTER_S = 3.0
SLOW_SCAN_MS = 1500

RECENT_ORDERS_SQL = "SELECT id, amount FROM orders WHERE customer_id = ? ORDER BY id DESC LIMIT 5"


class Pool:
    """Connection slots. A slot is 'active' for one statement or held open by a transaction."""

    def __init__(self):
        self.lock = threading.Lock()
        self.conns: dict[int, dict] = {}
        self.sessions: dict[str, float] = {}  # session id -> last heartbeat
        self.ids = itertools.count(1)

    def acquire(self, client: str, session: str, state: str, query: str) -> int:
        with self.lock:
            if len(self.conns) >= MAX_CONN:
                raise HTTPError(503, "FATAL: sorry, too many clients already", pool_in_use=len(self.conns))
            cid = next(self.ids)
            self.conns[cid] = {"pid": cid, "client": client, "session": session, "state": state,
                               "query": query, "since": time.time()}
            self.sessions[session] = time.time()
            return cid

    def release(self, cid: int):
        with self.lock:
            self.conns.pop(cid, None)

    def heartbeat(self, session: str):
        with self.lock:
            self.sessions[session] = time.time()

    def reap(self):
        now = time.time()
        with self.lock:
            dead = {s for s, t in self.sessions.items() if now - t > SESSION_DEAD_AFTER_S}
            for cid in [c for c, v in self.conns.items() if v["session"] in dead and v["state"] != "active"]:
                del self.conns[cid]
            for s in dead:
                if not any(v["session"] == s for v in self.conns.values()):
                    self.sessions.pop(s, None)

    def activity(self) -> list[dict]:
        now = time.time()
        with self.lock:
            return [{"pid": v["pid"], "client": v["client"], "state": v["state"],
                     "seconds_in_state": round(now - v["since"], 1), "query": v["query"]}
                    for v in sorted(self.conns.values(), key=lambda v: v["pid"])]


def main():
    state = config.state_dir()
    dbdir = state / "db"
    dbdir.mkdir(parents=True, exist_ok=True)
    path = dbdir / "shop.db"
    log = LogFile(state / "logs" / "db.log", "db")
    metrics = Counters()
    pool = Pool()
    stats: dict[str, dict] = {}
    stats_lock = threading.Lock()
    write_lock = threading.Lock()
    faults = {"fail_writes": False}
    tok_app, tok_mon, tok_admin = config.token("db_app"), config.token("db_monitor"), config.token("db_admin")

    def connect():
        c = sqlite3.connect(path, timeout=10)
        c.execute("PRAGMA journal_mode=WAL")
        return c

    # Schema and seed data (synthetic).
    with connect() as c:
        c.execute("CREATE TABLE IF NOT EXISTS orders (id INTEGER PRIMARY KEY, customer_id INTEGER, sku TEXT,"
                  " amount INTEGER, status TEXT, created REAL)")
        c.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_orders_customer ON orders(customer_id)")
        if c.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0:
            rnd = random.Random(1)
            c.executemany("INSERT INTO orders (customer_id, sku, amount, status, created) VALUES (?,?,?,?,?)",
                          [(rnd.randint(1, 400), rnd.choice(["TEE-01", "MUG-02", "CAP-03"]), rnd.randint(199, 1999),
                            "fulfilled", time.time() - rnd.randint(60, 86400)) for _ in range(3000)])

    def record(name: str, sql: str, ms: float):
        with stats_lock:
            s = stats.setdefault(name, {"name": name, "query": sql, "calls": 0, "total_ms": 0.0, "max_ms": 0.0,
                                        "recent": []})
            s["calls"] += 1
            s["total_ms"] += ms
            s["max_ms"] = max(s["max_ms"], ms)
            s["recent"] = (s["recent"] + [ms])[-30:]

    def plan_for(sql: str) -> list[str]:
        with connect() as c:
            return [r[3] for r in c.execute("EXPLAIN QUERY PLAN " + sql, (1,) * sql.count("?"))]

    def stmt(req, name: str, sql: str, fn):
        """Run one statement inside a pool slot and record its timing."""
        b = req.json()
        require_token(req, tok_app)
        cid = pool.acquire(b.get("client", "?"), b.get("session", "?"), "active", sql)
        t0 = time.time()
        try:
            return fn(b)
        finally:
            pool.release(cid)
            record(name, sql, (time.time() - t0) * 1000)

    app = App("db")

    @app.route("POST", "/q/recent_orders")
    def recent_orders(req):
        def run(b):
            if any("SCAN" in d for d in plan_for(RECENT_ORDERS_SQL)):
                time.sleep(SLOW_SCAN_MS / 1000)  # a full scan of a large table, scaled to the sandbox
            with connect() as c:
                rows = c.execute(RECENT_ORDERS_SQL, (int(b.get("customer_id", 0)),)).fetchall()
            return {"rows": rows}
        return stmt(req, "recent_orders", RECENT_ORDERS_SQL, run)

    INSERT_SQL = "INSERT INTO orders (customer_id, sku, amount, status, created) VALUES (?,?,?,'pending',?)"

    @app.route("POST", "/q/insert_order")
    def insert_order(req):
        def run(b):
            if faults["fail_writes"]:
                log.error("could not extend file \"base/orders\": No space left on device")
                raise HTTPError(500, "ERROR: could not extend file: No space left on device")
            with write_lock, connect() as c:
                cur = c.execute(INSERT_SQL, (int(b["customer_id"]), str(b["sku"]), int(b["amount"]), time.time()))
                return {"id": cur.lastrowid}
        return stmt(req, "insert_order", INSERT_SQL, run)

    FETCH_SQL = "SELECT id, sku FROM orders WHERE status = 'pending' ORDER BY id LIMIT 10"

    @app.route("POST", "/q/fetch_jobs")
    def fetch_jobs(req):
        def run(b):
            with connect() as c:
                return {"rows": c.execute(FETCH_SQL).fetchall()}
        return stmt(req, "fetch_jobs", FETCH_SQL, run)

    MARK_SQL = "UPDATE orders SET status = ? WHERE id = ?"

    @app.route("POST", "/q/mark_order")
    def mark_order(req):
        def run(b):
            with write_lock, connect() as c:
                c.execute(MARK_SQL, (str(b["status"]), int(b["id"])))
            return {"ok": True}
        return stmt(req, "mark_order", MARK_SQL, run)

    @app.route("POST", "/q/kv_get")
    def kv_get(req):
        def run(b):
            with connect() as c:
                r = c.execute("SELECT value FROM kv WHERE key = ?", (str(b["key"]),)).fetchone()
            return {"value": r[0] if r else None}
        return stmt(req, "kv_get", "SELECT value FROM kv WHERE key = ?", run)

    @app.route("POST", "/q/kv_set")
    def kv_set(req):
        def run(b):
            with write_lock, connect() as c:
                c.execute("INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                          (str(b["key"]), str(b["value"])))
            return {"ok": True}
        return stmt(req, "kv_set", "INSERT INTO kv ... ON CONFLICT DO UPDATE", run)

    # Transactions that hold a slot until commit (or until their session dies).
    @app.route("POST", "/tx/begin")
    def tx_begin(req):
        require_token(req, tok_app)
        b = req.json()
        cid = pool.acquire(b.get("client", "?"), b.get("session", "?"), "idle in transaction",
                           b.get("query", "BEGIN"))
        return {"conn": cid}

    @app.route("POST", "/tx/commit")
    def tx_commit(req):
        require_token(req, tok_app)
        pool.release(int(req.json().get("conn", 0)))
        return {"ok": True}

    @app.route("POST", "/hb")
    def hb(req):
        require_token(req, tok_app)
        pool.heartbeat(req.json().get("session", "?"))
        return {"ok": True}

    # Read-only monitor role.
    @app.route("GET", "/stat/activity")
    def stat_activity(req):
        require_token(req, tok_mon, tok_admin)
        return {"max_connections": MAX_CONN, "connections": pool.activity()}

    @app.route("GET", "/stat/statements")
    def stat_statements(req):
        require_token(req, tok_mon, tok_admin)
        with stats_lock:
            out = []
            for s in stats.values():
                recent = s["recent"] or [0.0]
                out.append({"name": s["name"], "query": s["query"], "calls": s["calls"],
                            "mean_ms": round(s["total_ms"] / max(1, s["calls"]), 1),
                            "recent_mean_ms": round(sum(recent) / len(recent), 1),
                            "max_ms": round(s["max_ms"], 1)})
        return {"statements": sorted(out, key=lambda s: -s["recent_mean_ms"])}

    @app.route("GET", "/stat/explain")
    def stat_explain(req):
        require_token(req, tok_mon, tok_admin)
        name = req.query.get("name", "")
        with stats_lock:
            s = stats.get(name)
        if not s or not s["query"].lstrip().upper().startswith("SELECT"):
            raise HTTPError(404, "unknown or non-SELECT statement name")
        with connect() as c:
            idx = [r[1] for r in c.execute("PRAGMA index_list('orders')")]
        return {"name": name, "query": s["query"], "plan": plan_for(s["query"]), "indexes_on_orders": idx}

    # Admin role: chaos injector only. hands never receives this token.
    @app.route("POST", "/admin/<what>")
    def admin(req):
        require_token(req, tok_admin)
        what, b = req.params["what"], req.json()
        if what == "drop_index":
            with write_lock, connect() as c:
                c.execute("DROP INDEX IF EXISTS idx_orders_customer")
            log.info("index idx_orders_customer dropped by migration 0042_cleanup")
        elif what == "create_index":
            with write_lock, connect() as c:
                c.execute("CREATE INDEX IF NOT EXISTS idx_orders_customer ON orders(customer_id)")
            log.info("index idx_orders_customer created")
        elif what == "fail_writes":
            faults["fail_writes"] = bool(b.get("on"))
        elif what == "insert_orders":
            with write_lock, connect() as c:
                c.executemany(INSERT_SQL, [(int(b.get("customer_id", 9000)), str(b["sku"]), 0, time.time())
                                           for _ in range(int(b.get("n", 1)))])
        elif what == "clear_pending":
            with write_lock, connect() as c:
                c.execute("UPDATE orders SET status = 'cancelled' WHERE status = 'pending'")
        else:
            raise HTTPError(404, "unknown admin operation")
        return {"ok": True}

    @app.route("GET", "/metrics")
    def get_metrics(req):
        act = pool.activity()
        m = metrics.snapshot()
        m.update({"pool_in_use": len(act), "pool_max": MAX_CONN,
                  "pool_idle_in_tx": sum(1 for a in act if a["state"] == "idle in transaction")})
        with stats_lock:
            for s in stats.values():
                m[f"stmt_calls.{s['name']}"] = s["calls"]
                m[f"stmt_total_ms.{s['name']}"] = round(s["total_ms"], 1)
        return m

    @app.route("GET", "/healthz")
    def healthz(req):
        return {"ok": True, "service": "db"}

    def reaper():
        while True:
            time.sleep(0.5)
            pool.reap()

    threading.Thread(target=reaper, daemon=True).start()
    log.info(f"db ready max_connections={MAX_CONN}")
    app.serve(config.port("db"))


if __name__ == "__main__":
    main()
