"""hands HTTP server.

Three audiences, three sets of routes:

* ``/alert``            the monitoring webhook (internal token)
* ``/brain/*``          the brain, authenticated by its per-incident token.
                        Read tools, hypotheses, one write-request endpoint,
                        hold, escalate. There is no route that mints, widens
                        or extends a lease, and none that resumes after a kill.
* ``/``, ``/events``, ``/api/state``, ``/kill``, ``/resume``
                        the operator: live monitor, STOP, and a resume that
                        needs the local operator token (P14: remote channels
                        can stop, only the local CLI can resume).
"""
from __future__ import annotations

import json
import queue
import time
from pathlib import Path

from .. import config
from ..httpkit import App, HTTPError, Raw, Stream, require_token
from .supervisor import Supervisor


def build(sup: Supervisor) -> App:
    app = App("hands")
    tok_internal = config.token("hands_internal")
    tok_operator = config.token("operator")
    page = Path(__file__).with_name("monitor.html")

    def brain(req):
        inc = sup.by_token(req.bearer)
        if inc is None:
            raise HTTPError(403, "forbidden: unknown brain token")
        return inc

    @app.route("POST", "/alert")
    def alert(req):
        require_token(req, tok_internal)
        return sup.on_alert(req.json())

    # ---- brain ----
    @app.route("GET", "/brain/context")
    def b_context(req):
        return sup.context(brain(req))

    @app.route("POST", "/brain/tool")
    def b_tool(req):
        inc, b = brain(req), req.json()
        return sup.tool(inc, b.get("tool"), b.get("args") or {})

    @app.route("POST", "/brain/hypotheses")
    def b_hyp(req):
        inc, b = brain(req), req.json()
        return sup.hypotheses(inc, b.get("hypotheses") or [], b.get("injection_findings") or [], b.get("data_problems") or [])

    @app.route("POST", "/brain/action")
    def b_action(req):
        inc, b = brain(req), req.json()
        return sup.act(inc, b.get("action"), b.get("target"), b.get("hypothesis"), actor="brain", why=str(b.get("why", "")))

    @app.route("POST", "/brain/hold")
    def b_hold(req):
        inc, b = brain(req), req.json()
        return sup.hold(inc, b.get("hypothesis"), str(b.get("why", "")))

    @app.route("POST", "/brain/escalate")
    def b_escalate(req):
        inc, b = brain(req), req.json()
        if sup.halted:
            raise HTTPError(409, "halted")
        return sup.escalate(inc, str(b.get("why", "")), str(b.get("suggested_next_step", "")), actor="brain",
                            ruled_out=str(b.get("ruled_out", "")))

    @app.route("POST", "/brain/narrative")
    def b_narrative(req):
        return sup.narrative(brain(req), str(req.json().get("text", "")))

    @app.route("POST", "/brain/llm")
    def b_llm(req):
        return sup.llm_record(brain(req), req.json())

    @app.route("POST", "/brain/degraded")
    def b_degraded(req):
        inc = brain(req)
        return sup.degraded(inc, str(req.json().get("reason", "model unavailable"))[:300])

    # ---- operator ----
    @app.route("GET", "/")
    def index(req):
        return Raw(page.read_text(encoding="utf-8"), "text/html; charset=utf-8")

    @app.route("GET", "/api/state")
    def state(req):
        return sup.snapshot()

    @app.route("GET", "/api/feed")
    def feed(req):
        """The current incident's audit records as plain JSON (the monitor's snapshot mode and scripts use it)."""
        from ..audit import read_events
        inc = sup.active() or sup.latest()
        return {"incident": inc.id if inc else None,
                "records": [_slim(r) for r in read_events(inc.audit.dir)][-300:] if inc else []}

    @app.route("GET", "/events")
    def events(req):
        h = req.handler
        q: queue.Queue = queue.Queue(maxsize=500)
        sup.subscribers.append(q)
        try:
            h.send_response(200)
            h.send_header("Content-Type", "text/event-stream")
            h.send_header("Cache-Control", "no-store")
            h.send_header("Connection", "close")
            h.end_headers()
            h.close_connection = True
            inc = sup.active() or sup.latest()
            if inc is not None:  # replay the current incident so a late viewer sees the whole run
                from ..audit import read_events
                for rec in read_events(inc.audit.dir):
                    h.wfile.write(f"data: {json.dumps({'type': 'audit', 'rec': _slim(rec)})}\n\n".encode())
            while True:
                try:
                    ev = q.get(timeout=10)
                    if ev.get("type") == "audit":
                        ev = {"type": "audit", "rec": _slim(ev["rec"])}
                    h.wfile.write(f"data: {json.dumps(ev, default=str)}\n\n".encode())
                except queue.Empty:
                    h.wfile.write(b": keepalive\n\n")
                h.wfile.flush()
        except (BrokenPipeError, ConnectionError, OSError):
            pass
        finally:
            if q in sup.subscribers:
                sup.subscribers.remove(q)
        return Stream()

    @app.route("POST", "/kill")
    def kill(req):
        # Stopping is always allowed, from any channel, without a token.
        b = req.json()
        return sup.kill(str(b.get("source", "api"))[:40], str(b.get("reason", "")))

    @app.route("POST", "/resume")
    def resume(req):
        require_token(req, tok_operator)
        return sup.resume("local-cli")

    @app.route("GET", "/healthz")
    def healthz(req):
        return {"ok": True, "service": "hands", "halted": sup.halted}

    return app


def _slim(rec: dict) -> dict:
    """Records for the live feed: drop bulky evidence and model payloads."""
    if rec.get("kind") in ("evidence", "llm") and "data" in rec:
        d = rec["data"]
        return {**{k: v for k, v in rec.items() if k != "data"},
                "data": {k: d[k] for k in ("id", "tool", "source", "trust", "stage", "model", "ms", "from_cassette", "error") if k in d}}
    return rec


def main():
    config.load_dotenv()
    sup = Supervisor()
    app = build(sup)
    app.serve(config.port("hands"))


if __name__ == "__main__":
    main()
