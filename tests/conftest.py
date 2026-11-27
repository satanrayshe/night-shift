"""Shared fixtures. Unit tests run against a fake box (no processes, no network)."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nightshift import config  # noqa: E402

for _name in config.TOKEN_NAMES:
    os.environ.setdefault("NS_TOKEN_" + _name.upper(), f"test-token-{_name}-0123456789")

FAST = {"scrape_s": 2, "alert_for_s": 8, "arming_s": 0.05, "verify_window_s": 4, "verify_timeout_s": 1.0,
        "green_min_s": 60, "watch_max_s": 1.0, "incident_deadline_s": 30, "lease_ttl_s": 600}

ALERT = {"alertname": "CheckoutErrorRate", "status": "firing",
         "labels": {"service": "checkout", "severity": "page", "alertname": "CheckoutErrorRate"},
         "annotations": {"summary": "Checkout 5xx ratio at the edge is above 20%", "signal": "checkout_error_ratio",
                         "threshold": 0.2},
         "value": 0.97, "startsAt": "2026-11-28T00:00:00Z", "starts_ts": 0.0, "fingerprint": "t"}


class FakeWorld:
    """A box whose every reading is set by the test. Records every write."""

    def __init__(self):
        now = time.time()
        self.writes: list[tuple] = []
        self.up = {"color": "green", "release": "v2.3.1", "port": 1}
        self.history = [
            {"ts": now - 4000, "version": "v2.3.0", "parent": None, "color": "blue", "files_changed": []},
            {"ts": now - 120, "version": "v2.3.1", "parent": "v2.3.0", "color": "green", "files_changed": ["checkout.py"]},
        ]
        self.log_counts = {"checkout_exception": 40, "recs-service timed out": 0, "payments upstream returned": 0}
        self.conns = []
        self.flag_map = {"CHECKOUT_RECS": "off"}
        self.statements = []
        self.health = {"scrape_age_s": 1.0, "scrape_interval_s": 2,
                       "targets": {t: {"up": True} for t in ("edge", "db", "worker", "upstream", "api-blue", "api-green")}}
        self.points_fn = lambda name, since: []
        self.alert_list = []
        self.procs = [{"name": n, "managed": n in config.MANAGED, "running": True} for n in
                      ("api-blue", "api-green", "worker", "db", "edge", "promlite")]
        self.standby = {"blue": "v2.3.0", "green": "v2.3.1"}
        self.synthetic_ok = True
        self.fail_writes = False

    # reads
    def edge_upstream(self): return dict(self.up)
    def deploy_history(self): return list(self.history)
    def log_count(self, service, needle, since_s): return self.log_counts.get(needle, 0)
    def db_activity(self): return {"max_connections": 20, "connections": list(self.conns)}
    def flags(self): return dict(self.flag_map)
    def db_statements(self): return {"statements": list(self.statements)}
    def monitor_health(self): return dict(self.health)
    def signal_points(self, name, since): return self.points_fn(name, since)
    def alerts(self): return list(self.alert_list)
    def ps(self): return list(self.procs)
    def api_health(self, color): return {"ok": True, "release": self.standby[color]}
    def summary(self): return {"signals": {}, "firing": [], "targets_up": {}}
    def synthetic_checkout(self): return self.synthetic_ok
    def fetch_allowed(self, url, allow):
        from nightshift.hands.world import World
        return World.fetch_allowed(self, url, allow)
    def fetch(self, url): return "status page text"
    def status_pages(self): return []
    # file-backed reads use the real implementations (path validation included)
    def channel_list(self, channel):
        from nightshift.hands.world import World
        return World.channel_list(self, channel)
    def channel_read(self, channel, name):
        from nightshift.hands.world import World
        return World.channel_read(self, channel, name)
    def log_lines(self, service, since_s=0, tail=400):
        from nightshift.hands.world import World
        return World.log_lines(self, service, since_s, tail)
    def release_file(self, version, name):
        from nightshift.hands.world import World
        return World.release_file(self, version, name)
    def db_explain(self, name):
        from nightshift.hands.world import World
        return World.db_explain(self, name)

    # writes
    def _w(self, *call):
        from nightshift.hands.world import SourceError
        if self.fail_writes:
            raise SourceError("box refused")
        self.writes.append(call)
        return {"ok": True}
    def proc(self, op, name): return self._w("proc", op, name)
    def edge_switch(self, color, release): return self._w("edge_switch", color, release)
    def flag_off(self, key): return self._w("flag_off", key)


def saturate_pool(world):
    world.conns = [{"pid": i, "client": "worker", "state": "idle in transaction", "query": "UPDATE inventory", "seconds_in_state": 30}
                   for i in range(20)]
    world.log_counts["checkout_exception"] = 0


@pytest.fixture
def world():
    return FakeWorld()


@pytest.fixture
def sup(tmp_path, world):
    from nightshift.hands.supervisor import Supervisor
    (tmp_path / "logs").mkdir()
    s = Supervisor(state=tmp_path, world=world, tun=dict(FAST), start_threads=False)
    s.spawn_brain = False
    world.state = tmp_path
    return s


@pytest.fixture
def inc(sup, world):
    """An open incident for a checkout error-rate alert, with a rollback-ready box."""
    alert = dict(ALERT, starts_ts=time.time() - 60)
    i = sup.open_incident(alert)
    i.hypotheses = [{"id": "H1", "title": "test", "confidence": 0.9, "cites": [{"evidence_id": "E1", "quote": "x"}]}]
    now = time.time()
    for ago in range(200, 95, -5):  # v2.3.0 was watched healthy for 100 s
        sup.store.ledger_observe("v2.3.0", "blue", True, now=now - ago)
    return i


def rules(result) -> dict:
    return {v["rule"]: v["ok"] for v in result["verdicts"]}
