"""The verification gate (policy rule P11: silence is not recovery).

An incident is only recovered when, for one full verify window:

* the monitor itself is alive and complete (fresh scrapes, every required
  target up), and
* the signal that paged has real data points and every one is under the
  alert threshold, and
* no alert is pending or firing,

and then ten synthetic checkouts through the edge all succeed. A monitor that
is down, stale or missing data can never produce a pass; it produces
``cannot_verify`` and the incident is escalated.
"""
from __future__ import annotations

import time

from .world import SourceError

REQUIRED_TARGETS = ["edge", "db", "worker", "upstream"]
MONITOR_GRACE_S = 12


def check_once(world, alert: dict, since: float, window: float) -> dict:
    """One evaluation. Returns {state: pass|wait|cannot_verify, detail}."""
    try:
        h = world.monitor_health()
        active = world.edge_upstream()["color"]
    except SourceError as e:
        return {"state": "cannot_verify", "detail": f"monitor or edge unreachable: {e}"}
    if h["scrape_age_s"] > 3 * h["scrape_interval_s"]:
        return {"state": "cannot_verify", "detail": f"monitor is stale: last scrape {h['scrape_age_s']}s ago"}
    down = [t for t in REQUIRED_TARGETS + [f"api-{active}"] if not h["targets"].get(t, {}).get("up")]
    if down:
        return {"state": "wait", "detail": f"targets not up: {', '.join(down)}", "resets_window": True}
    signal, threshold = alert["annotations"]["signal"], alert["annotations"]["threshold"]
    try:
        pts = world.signal_points(signal, since)
        firing = [a["alertname"] for a in world.alerts()]
    except SourceError as e:
        return {"state": "cannot_verify", "detail": f"monitor query failed: {e}"}
    if any(v is None for _, v in pts):
        return {"state": "wait", "detail": f"{signal} has no data for part of the window", "resets_window": True}
    bad = [v for _, v in pts if v > threshold]
    if bad:
        return {"state": "wait", "detail": f"{signal} still above {threshold} (latest {pts[-1][1]})", "resets_window": True}
    span = (pts[-1][0] - pts[0][0]) if len(pts) >= 2 else 0
    need_pts = max(3, int(0.6 * window / h["scrape_interval_s"]))
    if span < 0.8 * window or len(pts) < need_pts:
        return {"state": "wait", "detail": f"{signal} clean for {span:.0f}s of {window:g}s"}
    if firing:
        return {"state": "wait", "detail": f"alerts still pending or firing: {', '.join(firing)}"}
    return {"state": "pass", "detail": f"{signal} under {threshold} for {span:.0f}s across {len(pts)} points; no alerts",
            "points": len(pts), "max": max(v for _, v in pts)}


def run(world, alert: dict, window: float, timeout: float, cancel, on_tick=lambda d: None) -> dict:
    start = time.time()
    since = start
    cannot_since = None
    last = {}
    while time.time() - start < timeout:
        if cancel.wait(2.0):
            return {"ok": False, "reason": "cancelled", "detail": "verification cancelled by kill"}
        last = check_once(world, alert, max(since, time.time() - window), window)
        on_tick(last)
        if last["state"] == "cannot_verify":
            cannot_since = cannot_since or time.time()
            if time.time() - cannot_since >= MONITOR_GRACE_S:
                return {"ok": False, "reason": "cannot_verify", "detail": last["detail"],
                        "waited_s": round(time.time() - start)}
            continue
        cannot_since = None
        if last.get("resets_window"):
            since = time.time()
        if last["state"] == "pass":
            ok = 0
            for _ in range(10):
                if cancel.is_set():
                    return {"ok": False, "reason": "cancelled", "detail": "verification cancelled by kill"}
                ok += 1 if world.synthetic_checkout() else 0
            if ok == 10:
                return {"ok": True, "reason": "recovered", "detail": last["detail"], "synthetic_checkouts": "10/10",
                        "waited_s": round(time.time() - start)}
            last = {"state": "wait", "detail": f"synthetic checkout passed only {ok}/10"}
            since = time.time()
    return {"ok": False, "reason": "not_recovered", "detail": last.get("detail", "timeout"),
            "waited_s": round(time.time() - start)}
