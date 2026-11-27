"""Evidence features: facts about the box, computed in code at decision time.

Action preconditions (policy rule P3) are expressed over these names in
``runbooks.json``. The gateway recomputes them from the live box just before a
write; what the model believes is not an input.
"""
from __future__ import annotations

import time

from .world import SourceError


def compute(world, alert: dict | None = None) -> dict:
    f: dict = {}
    errors: list[str] = []

    def guard(name, fn):
        try:
            fn()
        except (SourceError, KeyError, ValueError, TypeError) as e:
            errors.append(f"{name}: {e}")

    def deploys():
        hist = [d for d in world.deploy_history() if d.get("parent")]
        f["deploy_recent"] = False
        f["release_changes_code"] = False
        f["errors_follow_deploy"] = False
        if hist:
            last = hist[-1]
            f["latest_release"] = last["version"]
            f["previous_release"] = last["parent"]
            f["deploy_age_s"] = round(time.time() - last["ts"])
            f["deploy_recent"] = f["deploy_age_s"] <= 1800
            f["release_changes_code"] = any(not p.startswith("static/") for p in last.get("files_changed", []))
            starts = (alert or {}).get("starts_ts")
            f["errors_follow_deploy"] = bool(f["deploy_recent"] and starts and starts >= last["ts"])

    def edge():
        up = world.edge_upstream()
        f["active_color"], f["active_release"] = up["color"], up["release"]
        f["api_exceptions_count"] = world.log_count(f"api-{up['color']}", "checkout_exception", 60)
        f["api_exceptions_recent"] = f["api_exceptions_count"] >= 5
        f["recs_timeouts_count"] = world.log_count(f"api-{up['color']}", "recs-service timed out", 60)
        f["recs_timeouts_recent"] = f["recs_timeouts_count"] >= 5
        f["payments_errors_count"] = world.log_count(f"api-{up['color']}", "payments upstream returned", 60)
        f["payments_failing"] = f["payments_errors_count"] >= 5
        f["payments_failing_now"] = world.log_count(f"api-{up['color']}", "payments upstream returned", 20) >= 3

    def pool():
        act = world.db_activity()
        conns, mx = act["connections"], act["max_connections"]
        held = sum(1 for c in conns if c["client"] == "worker" and c["state"] == "idle in transaction")
        f["db_pool_in_use"], f["db_pool_max"], f["worker_idle_in_tx"] = len(conns), mx, held
        f["db_pool_saturated"] = len(conns) >= 0.9 * mx
        f["pool_held_by_worker"] = held >= 0.8 * mx

    def flags():
        f["flag_checkout_recs_on"] = world.flags().get("CHECKOUT_RECS") == "on"

    def statements():
        slow = [s for s in world.db_statements()["statements"] if s["recent_mean_ms"] > 500]
        f["slow_statement"] = bool(slow)
        if slow:
            f["slow_statement_name"] = slow[0]["name"]

    def monitor():
        h = world.monitor_health()
        f["monitor_healthy"] = h["scrape_age_s"] <= 3 * h["scrape_interval_s"]

    for name, fn in (("deploys", deploys), ("edge", edge), ("pool", pool), ("flags", flags),
                     ("statements", statements), ("monitor", monitor)):
        guard(name, fn)
    f.setdefault("monitor_healthy", False)
    f["unavailable"] = errors
    return f
