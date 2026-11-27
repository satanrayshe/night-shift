"""Sandbox edge: a tiny reverse proxy with blue/green switching.

All customer traffic enters here. The edge measures what customers see (the
checkout error ratio and latency that the alert rules page on) and exposes an
admin endpoint to point at the other release colour.
"""
from __future__ import annotations

import http.client
import json
import time

from .. import config
from ..httpkit import App, Counters, HTTPError, LogFile, Raw, require_token

BUCKETS_MS = [50, 100, 250, 500, 1000, 2000, 5000]


def main():
    state = config.state_dir()
    log = LogFile(state / "logs" / "edge.log", "edge")
    metrics = Counters()
    tok_admin = config.token("edge_admin")
    cfg_path = state / "edge.json"
    if cfg_path.is_file():
        up = json.loads(cfg_path.read_text())
    else:
        up = {"color": "blue", "release": "unknown", "port": config.port("api-blue")}
    up.setdefault("tls_expired", False)

    def save():
        cfg_path.write_text(json.dumps(up))

    app = App("edge")

    def observe(path: str, status: int, ms: float):
        if path != "/checkout":
            return
        metrics.inc("checkout_requests_total")
        if status >= 500:
            metrics.inc("checkout_5xx_total")
        for b in BUCKETS_MS:
            if ms <= b:
                metrics.inc(f"checkout_latency_le.{b}")
        metrics.inc("checkout_latency_le.inf")

    def proxy(req):
        t0 = time.time()
        if up["tls_expired"]:
            status, body, ctype = 526, b'{"error":"tls handshake failed"}', "application/json"
            if int(t0 * 4) % 8 == 0:
                log.error("tls: handshake failed: certificate has expired (CN=shop.example.test, notAfter=Nov 27 00:00:00 2026 GMT)")
        else:
            try:
                conn = http.client.HTTPConnection("127.0.0.1", up["port"], timeout=10)
                headers = {"Content-Type": req.headers.get("Content-Type") or "application/json"}
                if req.headers.get("Authorization"):
                    headers["Authorization"] = req.headers["Authorization"]
                conn.request(req.method, req.handler.path, body=req.body or None, headers=headers)
                r = conn.getresponse()
                status, body, ctype = r.status, r.read(), r.getheader("Content-Type") or "application/json"
                conn.close()
            except (OSError, http.client.HTTPException) as e:
                status, body, ctype = 502, b'{"error":"bad gateway"}', "application/json"
                log.error(f"upstream api-{up['color']} unreachable: {type(e).__name__}")
        observe(req.path, status, (time.time() - t0) * 1000)
        return Raw(body, ctype, status)

    app.fallback = proxy

    @app.route("GET", "/admin/upstream")
    def get_upstream(req):
        require_token(req, tok_admin)
        return dict(up)

    @app.route("POST", "/admin/upstream")
    def set_upstream(req):
        require_token(req, tok_admin)
        b = req.json()
        if b.get("color") not in ("blue", "green"):
            raise HTTPError(400, "color must be blue or green")
        up.update(color=b["color"], port=config.port(f"api-{b['color']}"), release=str(b.get("release", "unknown")))
        save()
        log.info(f"upstream switched to api-{up['color']} release {up['release']} by {b.get('by', 'unknown')}")
        return dict(up)

    @app.route("POST", "/admin/fault")
    def set_fault(req):
        require_token(req, tok_admin)
        up["tls_expired"] = bool(req.json().get("tls_expired"))
        save()
        return dict(up)

    @app.route("GET", "/edge/metrics")
    def get_metrics(req):
        m = metrics.snapshot()
        m["active_is_green"] = 1 if up["color"] == "green" else 0
        return m

    @app.route("GET", "/edge/healthz")
    def healthz(req):
        return {"ok": True, "service": "edge", "color": up["color"], "release": up["release"]}

    save()
    log.info(f"edge up, upstream api-{up['color']}")
    app.serve(config.port("edge"))


if __name__ == "__main__":
    main()
