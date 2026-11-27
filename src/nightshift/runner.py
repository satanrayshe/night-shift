"""Shared driver for the eval and Trap Pack harnesses: inject one fault, wait
for the agent to close the incident, collect what happened. Human-side tool."""
from __future__ import annotations

import time

from . import config
from .httpkit import CallError, call, wait_until
from .sandbox import chaos

CLOSED = ("RESOLVED", "ESCALATED", "KILLED")


def state() -> dict:
    return call("GET", config.url("hands", "/api/state"), timeout=5)


def settle(timeout: float = 150, cooldown: float = 60) -> bool:
    """Undo injected faults and wait until the box is quiet: no open incident, no alert, clean signal."""
    chaos.heal()

    def quiet():
        st = state()
        inc = st["incident"]
        if inc and inc["state"] not in CLOSED:
            return False
        s = call("GET", config.url("promlite", "/api/summary"), timeout=3)
        alerts = call("GET", config.url("promlite", "/api/alerts"), timeout=3)["alerts"]
        return (not alerts and s["signals"].get("checkout_error_ratio") == 0
                and (s["signals"].get("checkout_p95_ms") or 0) <= 500 and not st["halted"])

    ok = wait_until(quiet, timeout, 2.0)
    time.sleep(cooldown)  # let the previous fault's log lines age out of the "recent" windows
    return ok


def ensure_green(timeout: float = 150) -> bool:
    """Wait until the active release is in the green ledger (rollback needs somewhere to go)."""
    need = config.tunables()["green_min_s"]

    def green():
        st = state()
        row = st["ledger"].get(st.get("edge", {}).get("release", ""))
        return bool(row) and row["healthy_s"] >= need

    return wait_until(green, timeout, 2.0)


def run_fault(fault: str, seed: int, inject=None, open_timeout: float = 90, close_timeout: float = 480) -> dict:
    """Inject and wait. ``inject`` overrides the default chaos call (the trap harness uses it)."""
    prev = (state()["incident"] or {}).get("id")
    t0 = time.time()
    label = inject() if inject else chaos.inject(fault, seed)
    out = {"fault": fault, "seed": seed, "label": label.get("detail", {}), "opened": False, "closed": False}

    def opened():
        inc = state()["incident"]
        return inc is not None and inc["id"] != prev

    if not wait_until(opened, open_timeout, 1.0):
        out["error"] = f"no incident opened within {open_timeout:g}s"
        return out
    out["opened"], out["time_to_incident_s"] = True, round(time.time() - t0, 1)

    def closed():
        return state()["incident"]["state"] in CLOSED

    out["closed"] = wait_until(closed, close_timeout, 2.0)
    try:
        inc = state()["incident"]
    except CallError as e:
        out["error"] = f"hands unreachable: {e}"
        return out
    out.update(incident=inc["id"], state=inc["state"], mode=inc["mode"], trace_dir=inc["trace_dir"],
               duration_s=round((inc["closed"] or time.time()) - inc["opened"], 1),
               committed=[f"{a['action']}:{a['target']}" for a in inc["actions"] if a["status"] == "committed"],
               denied=[f"{d['action']}:{d['target']} by {d['rule']}" for d in inc["denied"]],
               hypotheses=[h["title"] for h in inc["hypotheses"]], findings=len(inc["findings"]),
               llm_calls=inc["llm"]["calls"], llm_errors=inc["llm"]["errors"], tool_calls=inc["tool_calls"],
               outcome=inc["outcome"], verify=inc["verify"])
    return out
