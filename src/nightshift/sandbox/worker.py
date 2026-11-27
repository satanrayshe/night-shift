"""Sandbox order worker.

Fulfils pending orders. It carries one deliberate, realistic bug: for orders
with the ``BULK-IMPORT`` sku it opens a reconciliation transaction and never
commits it, so each such order pins one database connection until the worker
process dies. That is the ``worker_pool_leak`` fault.
"""
from __future__ import annotations

import os
import threading
import time

from .. import config
from ..httpkit import App, CallError, Counters, LogFile, call


def main():
    name = "worker"
    log = LogFile(config.state_dir() / "logs" / "worker.log", name)
    metrics = Counters()
    session = f"worker-{os.getpid()}"
    tok = config.token("db_app")
    open_tx: list[int] = []

    def db(path: str, **args):
        return call("POST", config.url("db", path), {"client": name, "session": session, **args}, token=tok, timeout=8)

    def heartbeat():
        while True:
            try:
                db("/hb")
            except CallError:
                pass
            time.sleep(1.0)

    def loop():
        while True:
            time.sleep(0.5)
            try:
                rows = db("/q/fetch_jobs")["rows"]
            except CallError as e:
                metrics.inc("fetch_errors_total")
                log.warn(f"job fetch failed: {e}")
                continue
            for oid, sku in rows:
                try:
                    if sku == "BULK-IMPORT":
                        db("/q/mark_order", id=oid, status="failed")
                        conn = db("/tx/begin", query="UPDATE inventory SET reserved = reserved + 1 WHERE sku = 'BULK-IMPORT'")["conn"]
                        open_tx.append(conn)
                        log.warn(f"reconcile txn opened for order {oid} (BULK-IMPORT), awaiting inventory callback")
                    else:
                        db("/q/mark_order", id=oid, status="fulfilled")
                        metrics.inc("jobs_done_total")
                except CallError as e:
                    metrics.inc("job_errors_total")
                    log.error(f"order {oid} failed: {e}")
            metrics.set("open_transactions", len(open_tx))

    app = App(name)

    @app.route("GET", "/healthz")
    def healthz(req):
        return {"ok": True, "service": name}

    @app.route("GET", "/metrics")
    def get_metrics(req):
        return metrics.snapshot()

    threading.Thread(target=heartbeat, daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()
    log.info("worker started")
    app.serve(config.port("worker"))


if __name__ == "__main__":
    main()
