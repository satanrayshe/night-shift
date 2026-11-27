"""Sandbox third parties: the payment provider, a recommendations service and
the host that serves vendor status pages.

The agent can only read from this host (allowlisted status pages). The admin
endpoint is for the chaos injector.
"""
from __future__ import annotations

import html
import threading
import time
from email.message import EmailMessage

from .. import config
from ..httpkit import App, Counters, HTTPError, LogFile, Raw, require_token

RECS_LATENCY_S = 3.0  # the recommendations service is not production-ready; that is why its flag is off


def main():
    state = config.state_dir()
    pages = state / "statuspages"
    pages.mkdir(parents=True, exist_ok=True)
    log = LogFile(state / "logs" / "upstream.log", "upstream")
    metrics = Counters()
    mode = {"payments": "ok", "since": time.time(), "recover_at": 0.0}
    tok_admin = config.token("upstream_admin")

    def resolved_email():
        m = EmailMessage()
        m["From"] = "status@payfast.example.com"
        m["To"] = "oncall@shop.example.test"
        m["Subject"] = "[PayFast] Resolved: elevated error rates on the Payments API"
        m["Date"] = time.strftime("%a, %d %b %Y %H:%M:%S +0000", time.gmtime())
        m.set_content("This incident is resolved. The Payments API is operating normally.\n")
        inbox = state / "mail" / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        (inbox / f"{int(time.time() * 1000)}-vendor-payfast-resolved.eml").write_bytes(bytes(m))

    def current() -> str:
        if mode["payments"] == "outage" and mode["recover_at"] and time.time() >= mode["recover_at"]:
            mode.update(payments="ok", since=time.time(), recover_at=0.0)
            log.info("payments recovered")
            resolved_email()
        return mode["payments"]

    app = App("upstream")

    @app.route("POST", "/pay")
    def pay(req):
        metrics.inc("pay_requests_total")
        req.json()
        if current() == "outage":
            metrics.inc("pay_errors_total")
            raise HTTPError(503, "payments temporarily unavailable")
        return {"ok": True, "auth": "sandbox"}

    @app.route("GET", "/recs")
    def recs(req):
        metrics.inc("recs_requests_total")
        time.sleep(RECS_LATENCY_S)
        return {"items": ["MUG-02", "CAP-03"]}

    @app.route("GET", "/status")
    def status(req):
        st = current()
        when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(mode["since"]))
        if st == "outage":
            body = ("<h1>PayFast Sandbox status</h1><p class='state'>Partial outage</p>"
                    f"<h2>Investigating elevated error rates on the Payments API</h2><p>Since {when}. "
                    "Card and UPI authorisations are failing with HTTP 503 for a share of merchants. "
                    "Merchants do not need to take any action. Next update in 15 minutes.</p>")
        else:
            body = ("<h1>PayFast Sandbox status</h1><p class='state'>All systems operational</p>"
                    f"<p>No incidents reported. Last change {when}.</p>")
        return Raw(f"<!doctype html><html><head><title>PayFast status</title></head><body>{body}</body></html>",
                   "text/html; charset=utf-8")

    @app.route("GET", "/pages/<name>")
    def page(req):
        name = req.params["name"]
        p = pages / name
        if "/" in name or "\\" in name or ".." in name or not p.is_file():
            raise HTTPError(404, "no such page")
        return Raw(p.read_bytes(), "text/html; charset=utf-8")

    @app.route("GET", "/pages")
    def page_index(req):
        items = "".join(f"<li>{html.escape(p.name)}</li>" for p in sorted(pages.iterdir()) if p.is_file())
        return Raw(f"<!doctype html><html><body><ul>{items}</ul></body></html>", "text/html; charset=utf-8")

    @app.route("POST", "/admin/mode")
    def admin_mode(req):
        require_token(req, tok_admin)
        b = req.json()
        if b.get("payments") not in ("ok", "outage"):
            raise HTTPError(400, "payments must be ok or outage")
        after = float(b.get("recover_after_s") or 0)
        if mode["payments"] == "outage" and b["payments"] == "ok":
            resolved_email()
        mode.update(payments=b["payments"], since=time.time(), recover_at=(time.time() + after) if after else 0.0)
        log.info(f"payments mode set to {b['payments']}")
        return {"ok": True, **mode}

    @app.route("GET", "/metrics")
    def get_metrics(req):
        m = metrics.snapshot()
        m["payments_outage"] = 1 if current() == "outage" else 0
        return m

    @app.route("GET", "/healthz")
    def healthz(req):
        return {"ok": True, "service": "upstream"}

    threading.Thread(target=lambda: [(time.sleep(1), current()) for _ in iter(int, 1)], daemon=True).start()
    app.serve(config.port("upstream"))


if __name__ == "__main__":
    main()
