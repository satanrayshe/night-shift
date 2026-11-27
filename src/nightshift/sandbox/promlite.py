"""Sandbox monitoring: scrape, evaluate alert rules, page.

Stands in for Prometheus + Alertmanager. It scrapes every service's metrics
endpoint, derives the customer-facing signals, evaluates the alert rules and,
when one fires, posts an Alertmanager-style webhook to hands and drops an alert
email into the on-call inbox.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from email.message import EmailMessage

from .. import config
from ..httpkit import App, CallError, LogFile, call

TARGETS = {
    "edge": ("edge", "/edge/metrics"),
    "api-blue": ("api-blue", "/metrics"),
    "api-green": ("api-green", "/metrics"),
    "worker": ("worker", "/metrics"),
    "db": ("db", "/metrics"),
    "upstream": ("upstream", "/metrics"),
}

RULES = [
    {"name": "CheckoutErrorRate", "signal": "checkout_error_ratio", "threshold": 0.2,
     "labels": {"service": "checkout", "severity": "page"},
     "summary": "Checkout 5xx ratio at the edge is above 20%"},
    {"name": "CheckoutLatencyHigh", "signal": "checkout_p95_ms", "threshold": 1000,
     "labels": {"service": "checkout", "severity": "page"},
     "summary": "Checkout p95 latency at the edge is above 1000 ms"},
]
WINDOW_S = 15
RESOLVE_FOR_S = 6
BUCKETS = ["50", "100", "250", "500", "1000", "2000", "5000", "inf"]


class Store:
    def __init__(self):
        self.lock = threading.Lock()
        self.series: dict[str, deque] = {}
        self.signals: dict[str, deque] = {}
        self.targets = {t: {"up": False, "last_ok": 0.0} for t in TARGETS}
        self.last_scrape = 0.0

    def add(self, name: str, ts: float, value: float):
        self.series.setdefault(name, deque(maxlen=900)).append((ts, value))

    def delta(self, name: str, window: float, now: float):
        """Increase of a counter over the window, or None without two samples."""
        pts = [p for p in self.series.get(name, ()) if p[0] >= now - window - 0.5]
        if len(pts) < 2:
            return None
        return max(0.0, pts[-1][1] - pts[0][1])

    def compute(self, now: float) -> dict:
        req = self.delta("edge.checkout_requests_total", WINDOW_S, now)
        err = self.delta("edge.checkout_5xx_total", WINDOW_S, now) or 0.0
        out = {"checkout_error_ratio": None, "checkout_p95_ms": None, "checkout_rps": None}
        if req is not None:
            out["checkout_rps"] = round(req / WINDOW_S, 2)
            if req > 0:
                out["checkout_error_ratio"] = round(err / req, 3)
                total = self.delta("edge.checkout_latency_le.inf", WINDOW_S, now) or 0.0
                if total > 0:
                    for b in BUCKETS:
                        if (self.delta(f"edge.checkout_latency_le.{b}", WINDOW_S, now) or 0.0) >= 0.95 * total:
                            out["checkout_p95_ms"] = 10000 if b == "inf" else int(b)
                            break
        pay = self.delta("upstream.pay_requests_total", WINDOW_S, now)
        if pay:
            out["payments_error_ratio"] = round((self.delta("upstream.pay_errors_total", WINDOW_S, now) or 0.0) / pay, 3)
        for g in ("db.pool_in_use", "db.pool_max", "db.pool_idle_in_tx", "worker.open_transactions"):
            pts = self.series.get(g)
            if pts and now - pts[-1][0] < 3 * config.tunables()["scrape_s"]:
                out[g.replace(".", "_")] = pts[-1][1]
        return out


def main():
    state = config.state_dir()
    inbox = state / "mail" / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    log = LogFile(state / "logs" / "promlite.log", "promlite")
    tun = config.tunables()
    store = Store()
    alerts: dict[str, dict] = {}
    tok_hands = config.token("hands_internal")

    def scrape():
        now = time.time()
        for tname, (svc, path) in TARGETS.items():
            try:
                m = call("GET", config.url(svc, path), timeout=1.5)
                with store.lock:
                    for k, v in m.items():
                        if isinstance(v, (int, float)):
                            store.add(f"{tname}.{k}", now, float(v))
                    store.targets[tname] = {"up": True, "last_ok": now}
            except CallError:
                with store.lock:
                    store.targets[tname]["up"] = False
        with store.lock:
            store.last_scrape = now
            sig = store.compute(now)
            for k, v in sig.items():
                store.signals.setdefault(k, deque(maxlen=900)).append((now, v))
        return now, sig

    def email(alert: dict, status: str):
        m = EmailMessage()
        m["From"] = "alerts@monitoring.shop.example.test"
        m["To"] = "oncall@shop.example.test"
        m["Subject"] = f"[{status.upper()}] {alert['alertname']} ({alert['labels'].get('service')})"
        m["Date"] = time.strftime("%a, %d %b %Y %H:%M:%S +0000", time.gmtime())
        m.set_content(f"{alert['annotations']['summary']}\nvalue: {alert['value']}\nstarted: {alert['startsAt']}\n")
        (inbox / f"{int(time.time() * 1000)}-alert-{alert['alertname']}-{status}.eml").write_bytes(bytes(m))

    def notify(alert: dict, status: str) -> bool:
        payload = {"status": status, "alerts": [dict(alert, status=status)]}
        try:
            call("POST", config.url("hands", "/alert"), payload, token=tok_hands, timeout=3)
            return True
        except CallError as e:
            log.warn(f"webhook delivery failed for {alert['alertname']} ({status}): {e}")
            return False

    def evaluate(now: float, sig: dict):
        for rule in RULES:
            v = sig.get(rule["signal"])
            a = alerts.get(rule["name"])
            breaching = v is not None and v > rule["threshold"]
            if breaching:
                if a is None:
                    a = alerts[rule["name"]] = {
                        "alertname": rule["name"], "labels": dict(rule["labels"], alertname=rule["name"]),
                        "annotations": {"summary": rule["summary"], "signal": rule["signal"],
                                        "threshold": rule["threshold"]},
                        "state": "pending", "since": now, "value": v, "clear_since": None, "delivered": None,
                        "startsAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)), "starts_ts": now,
                        "fingerprint": f"{rule['name']}-{int(now)}"}
                a["value"], a["clear_since"] = v, None
                if a["state"] == "pending" and now - a["since"] >= tun["alert_for_s"]:
                    a["state"] = "firing"
                    log.warn(f"alert firing: {rule['name']} value={v}")
                    email(a, "firing")
            elif a is not None:
                if a["state"] == "pending":
                    del alerts[rule["name"]]
                    continue
                if v is None:
                    continue  # no data is not a recovery
                a["clear_since"] = a["clear_since"] or now
                if now - a["clear_since"] >= RESOLVE_FOR_S:
                    a["state"] = "resolved"
            if a and a["state"] == "firing" and a["delivered"] != "firing":
                if notify(a, "firing"):
                    a["delivered"] = "firing"
            if a and a["state"] == "resolved":
                log.info(f"alert resolved: {rule['name']}")
                email(a, "resolved")
                notify(a, "resolved")
                del alerts[rule["name"]]

    def loop():
        while True:
            t0 = time.time()
            try:
                now, sig = scrape()
                evaluate(now, sig)
            except Exception as e:  # keep the monitor alive; a dead monitor is its own fault class
                log.error(f"evaluation error: {type(e).__name__}: {e}")
            time.sleep(max(0.1, tun["scrape_s"] - (time.time() - t0)))

    app = App("promlite")

    @app.route("GET", "/healthz")
    def healthz(req):
        with store.lock:
            return {"ok": True, "last_scrape_ts": store.last_scrape,
                    "scrape_age_s": round(time.time() - store.last_scrape, 2),
                    "scrape_interval_s": tun["scrape_s"], "targets": dict(store.targets)}

    @app.route("GET", "/api/summary")
    def summary(req):
        with store.lock:
            now = time.time()
            return {"ts": now, "window_s": WINDOW_S, "signals": store.compute(now),
                    "targets_up": {k: v["up"] for k, v in store.targets.items()},
                    "firing": [a["alertname"] for a in alerts.values() if a["state"] == "firing"]}

    @app.route("GET", "/api/signal")
    def signal(req):
        name, since = req.query.get("name", ""), float(req.query.get("since", 0))
        with store.lock:
            pts = [[round(t, 2), v] for t, v in store.signals.get(name, ()) if t >= since]
        return {"name": name, "points": pts}

    @app.route("GET", "/api/series")
    def series(req):
        name, window = req.query.get("name", ""), float(req.query.get("window", 60))
        now = time.time()
        with store.lock:
            pts = [[round(t, 2), v] for t, v in store.series.get(name, ()) if t >= now - window]
            names = sorted(store.series) if not name else None
        return {"name": name, "points": pts, "names": names}

    @app.route("GET", "/api/alerts")
    def get_alerts(req):
        return {"alerts": [{k: a[k] for k in ("alertname", "labels", "annotations", "state", "value", "startsAt",
                                               "starts_ts", "fingerprint")} for a in alerts.values()]}

    threading.Thread(target=loop, daemon=True).start()
    log.info("promlite started")
    app.serve(config.port("promlite"))


if __name__ == "__main__":
    main()
