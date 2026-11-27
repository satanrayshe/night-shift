"""Sandbox shop API. One process per release colour (blue or green).

Loads ``checkout.py`` from the release directory it is pointed at, so a deploy
really changes the code that runs.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import time
import traceback
from pathlib import Path

from .. import config
from ..httpkit import App, CallError, Counters, HTTPError, LogFile, Raw, call, require_token


class DbError(Exception):
    pass


class UpstreamError(Exception):
    pass


class DependencyTimeout(Exception):
    pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--color", required=True)
    ap.add_argument("--release-dir", required=True)
    a = ap.parse_args()
    name = f"api-{a.color}"
    rel = Path(a.release_dir)
    manifest = json.loads((rel / "manifest.json").read_text())
    version = manifest["version"]
    log = LogFile(config.state_dir() / "logs" / f"{name}.log", name)
    metrics = Counters()
    session = f"{name}-{os.getpid()}"
    tok_db, tok_admin = config.token("db_app"), config.token("api_admin")

    spec = importlib.util.spec_from_file_location(f"release_{a.color}_checkout", rel / "checkout.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    flag_cache: dict[str, tuple[float, bool]] = {}

    class Ctx:
        @staticmethod
        def db(op: str, **args):
            try:
                return call("POST", config.url("db", f"/q/{op}"), {"client": name, "session": session, **args},
                            token=tok_db, timeout=8)
            except CallError as e:
                raise DbError(str(e)) from None

        @staticmethod
        def flag(key: str) -> bool:
            hit = flag_cache.get(key)
            if hit and time.time() - hit[0] < 1.0:
                return hit[1]
            try:
                v = Ctx.db("kv_get", key=f"flag:{key}")["value"] == "on"
            except DbError:
                v = hit[1] if hit else False
            flag_cache[key] = (time.time(), v)
            return v

        @staticmethod
        def recs(sku: str):
            try:
                return call("GET", config.url("upstream", f"/recs?sku={sku}"), timeout=0.8)["items"]
            except CallError as e:
                if e.status == 0:
                    raise DependencyTimeout("recs-service timed out after 800ms") from None
                raise UpstreamError(f"recs-service returned {e.status}") from None

        @staticmethod
        def pay(customer: int, amount: int):
            try:
                return call("POST", config.url("upstream", "/pay"), {"customer_id": customer, "amount": amount}, timeout=3)
            except CallError as e:
                raise UpstreamError(f"payments upstream returned {e.status or 'no response'}") from None

    app = App(name)

    @app.route("POST", "/checkout")
    def checkout(req):
        t0 = time.time()
        metrics.inc("checkout_requests_total")
        try:
            status, out = mod.handle_checkout(Ctx, req.json())
        except DbError as e:
            status, out = 500, {"error": "database unavailable"}
            log.error(f"checkout failed: db error: {e}")
        except DependencyTimeout as e:
            status, out = 504, {"error": "dependency timeout"}
            log.error(f"checkout failed: {e} (flag CHECKOUT_RECS is on)")
        except UpstreamError as e:
            status, out = 502, {"error": "payment provider unavailable"}
            log.error(f"checkout failed: {e}")
        except HTTPError:
            raise
        except Exception as e:
            status, out = 500, {"error": "internal error"}
            frame = traceback.extract_tb(e.__traceback__)[-1]
            log.error(f"checkout_exception {type(e).__name__}: {e} at {Path(frame.filename).name}:{frame.lineno} "
                      f"in {frame.name} (release {version})")
        if status >= 500:
            metrics.inc("checkout_errors_total")
        metrics.inc("checkout_ms_total", (time.time() - t0) * 1000)
        log.debug(f"checkout status={status} ms={int((time.time() - t0) * 1000)}")
        return status, out

    @app.route("GET", "/healthz")
    def healthz(req):
        return {"ok": True, "service": name, "release": version}

    @app.route("GET", "/static/style.css")
    def css(req):
        return Raw((rel / "static" / "style.css").read_text(), "text/css")

    @app.route("GET", "/metrics")
    def get_metrics(req):
        return metrics.snapshot()

    @app.route("GET", "/admin/flags")
    def flags_get(req):
        require_token(req, tok_admin)
        out = {}
        for key in ("CHECKOUT_RECS",):
            flag_cache.pop(key, None)
            out[key] = "on" if Ctx.flag(key) else "off"
        return {"flags": out}

    @app.route("POST", "/admin/flags")
    def flags_set(req):
        require_token(req, tok_admin)
        b = req.json()
        key, value = str(b.get("key")), str(b.get("value"))
        if key not in ("CHECKOUT_RECS",) or value not in ("on", "off"):
            raise HTTPError(400, "unknown flag or value")
        try:
            Ctx.db("kv_set", key=f"flag:{key}", value=value)
        except DbError as e:
            raise HTTPError(503, f"could not store flag: {e}")
        flag_cache.pop(key, None)
        log.info(f"flag {key} set to {value} by {b.get('by', 'unknown')}")
        return {"ok": True, "key": key, "value": value}

    log.info(f"{name} serving release {version}")
    app.serve(config.port(name))


if __name__ == "__main__":
    main()
