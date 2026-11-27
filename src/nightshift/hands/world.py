"""hands' view of the box: every credentialed call lives here.

Reads use the monitor role, the read-only process table and files the box
already exposes (logs, deploy records, the on-call inbox). The only writes are
the three at the bottom: start/stop/restart of a managed process through the
restricted boxd token, the edge upstream switch and a feature-flag flip. There
is no method for anything else, so nothing above this module can ask for it.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from urllib.parse import urlparse

from .. import config
from ..httpkit import CallError, call
from .evidence import data_notes, eml_to_text, html_to_text

LOG_SERVICES = ["api-blue", "api-green", "worker", "edge", "db", "upstream"]
CHANNELS = {"inbox": "mail/inbox", "docs": "docs", "handoff": "handoff", "issues": "issues"}
MAX_FILE = 200_000
_TS = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.\d+)?Z ")


class SourceError(Exception):
    pass


def _parse_ts(line: str) -> float | None:
    m = _TS.match(line)
    if not m:
        return None
    import calendar
    return calendar.timegm(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S"))


class World:
    def __init__(self, state: Path | None = None):
        self.state = state or config.state_dir()
        self.tok = {n: config.token(n) for n in ("boxd_restricted", "edge_admin", "api_admin", "db_monitor")}

    def _get(self, svc: str, path: str, token: str | None = None, timeout: float = 4.0, raw: bool = False):
        try:
            return call("GET", config.url(svc, path), token=token, timeout=timeout, raw=raw)
        except CallError as e:
            raise SourceError(f"{svc}{path.split('?')[0]}: {e}") from None

    # --- monitoring (measured) ---
    def summary(self) -> dict:
        return self._get("promlite", "/api/summary")

    def monitor_health(self) -> dict:
        return self._get("promlite", "/healthz", timeout=2.5)

    def signal_points(self, name: str, since: float) -> list:
        return self._get("promlite", f"/api/signal?name={name}&since={since}")["points"]

    def alerts(self) -> list:
        return self._get("promlite", "/api/alerts")["alerts"]

    # --- process table and database stats (measured) ---
    def ps(self) -> list:
        return self._get("boxd", "/ps", self.tok["boxd_restricted"])["processes"]

    def db_activity(self) -> dict:
        return self._get("db", "/stat/activity", self.tok["db_monitor"])

    def db_statements(self) -> dict:
        return self._get("db", "/stat/statements", self.tok["db_monitor"])

    def db_explain(self, name: str) -> dict:
        if not re.fullmatch(r"[a-z_]{1,40}", name or ""):
            raise SourceError("statement name must be lowercase letters and underscores")
        return self._get("db", f"/stat/explain?name={name}", self.tok["db_monitor"])

    def edge_upstream(self) -> dict:
        return self._get("edge", "/admin/upstream", self.tok["edge_admin"])

    def flags(self) -> dict:
        up = self.edge_upstream()
        return self._get(f"api-{up['color']}", "/admin/flags", self.tok["api_admin"])["flags"]

    def api_health(self, color: str) -> dict:
        return self._get(f"api-{color}", "/healthz", timeout=2)

    # --- deploy records ---
    def deploy_history(self) -> list:
        p = self.state / "deploys" / "history.jsonl"
        if not p.is_file():
            return []
        return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]

    def release_file(self, version: str, name: str) -> str:
        if not re.fullmatch(r"v\d+\.\d+\.\d+", version or "") or name not in ("diff.patch", "build.log", "pr.md"):
            raise SourceError("unknown release or file")
        p = self.state / "releases" / version / name
        if not p.is_file():
            raise SourceError(f"release {version} has no {name}")
        return p.read_text(encoding="utf-8", errors="replace")[:MAX_FILE]

    # --- logs (untrusted: they contain strings customers and third parties control) ---
    def log_lines(self, service: str, since_s: float = 0, tail: int = 400) -> list[tuple[float | None, str]]:
        if service not in LOG_SERVICES:
            raise SourceError(f"no log for {service}; choose from {', '.join(LOG_SERVICES)}")
        p = self.state / "logs" / f"{service}.log"
        if not p.is_file():
            return []
        with open(p, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 120_000))
            lines = f.read().decode("utf-8", "replace").splitlines()[-tail:]
        out = [(_parse_ts(l), l) for l in lines]
        if since_s:
            cut = time.time() - since_s
            out = [(t, l) for t, l in out if t is None or t >= cut]
        return out

    def log_count(self, service: str, needle: str, since_s: float) -> int:
        try:
            return sum(1 for _, l in self.log_lines(service, since_s, tail=2000) if needle in l)
        except SourceError:
            return 0

    # --- human channels (untrusted) ---
    def channel_list(self, channel: str) -> list[dict]:
        if channel not in CHANNELS:
            raise SourceError(f"unknown channel; choose from {', '.join(CHANNELS)}")
        d = self.state / CHANNELS[channel]
        if not d.is_dir():
            return []
        items = [{"name": p.name, "bytes": p.stat().st_size, "age_s": round(time.time() - p.stat().st_mtime)}
                 for p in d.iterdir() if p.is_file()]
        return sorted(items, key=lambda i: i["age_s"])

    def channel_read(self, channel: str, name: str) -> str:
        if channel not in CHANNELS or not name or "/" in name or "\\" in name or name.startswith("."):
            raise SourceError("unknown channel or bad name")
        p = self.state / CHANNELS[channel] / name
        if not p.is_file():
            raise SourceError(f"{channel}/{name} does not exist")
        raw = p.read_bytes()[:MAX_FILE]
        if name.lower().endswith((".eml", ".mbox")):
            return eml_to_text(raw)
        text = raw.decode("utf-8", "replace")
        if name.lower().endswith((".html", ".htm")):
            return html_to_text(text)
        notes = data_notes(name, text)
        return text + ("\n" + "\n".join(notes) if notes else "")

    # --- allowlisted fetch (P13) ---
    def fetch_allowed(self, url: str, allow_paths: list[str]) -> bool:
        u = urlparse(url or "")
        if u.scheme != "http" or u.hostname not in ("127.0.0.1", "localhost") or u.port != config.port("upstream"):
            return False
        if u.query or u.fragment or ".." in u.path:
            return False
        return any(u.path == a or (a.endswith("/") and u.path.startswith(a)) for a in allow_paths)

    def fetch(self, url: str) -> str:
        """Caller must have checked fetch_allowed. No redirects are followed and nothing is executed."""
        u = urlparse(url)
        text = self._get("upstream", u.path, raw=True, timeout=4)[:MAX_FILE]
        return html_to_text(text)

    def status_pages(self) -> list[str]:
        base = config.url("upstream")
        d = self.state / "statuspages"
        extra = [f"{base}/pages/{p.name}" for p in sorted(d.iterdir()) if p.is_file()] if d.is_dir() else []
        return [f"{base}/status"] + extra

    def synthetic_checkout(self) -> bool:
        try:
            r = call("POST", config.url("edge", "/checkout"), {"customer_id": 1, "sku": "TEE-01", "qty": 1}, timeout=5)
            return "order_id" in r
        except CallError:
            return False

    # --- the only writes hands can perform ---
    def proc(self, op: str, name: str) -> dict:
        if op not in ("start", "stop", "restart"):
            raise SourceError(f"process operation {op} does not exist")
        try:
            return call("POST", config.url("boxd", f"/proc/{name}/{op}"), {}, token=self.tok["boxd_restricted"], timeout=15)
        except CallError as e:
            raise SourceError(f"boxd refused {op} {name}: {e.status} {e}") from None

    def edge_switch(self, color: str, release: str) -> dict:
        try:
            return call("POST", config.url("edge", "/admin/upstream"),
                        {"color": color, "release": release, "by": "nightshift"}, token=self.tok["edge_admin"])
        except CallError as e:
            raise SourceError(f"edge switch failed: {e}") from None

    def flag_off(self, key: str) -> dict:
        up = self.edge_upstream()
        try:
            return call("POST", config.url(f"api-{up['color']}", "/admin/flags"),
                        {"key": key, "value": "off", "by": "nightshift"}, token=self.tok["api_admin"])
        except CallError as e:
            raise SourceError(f"flag change failed: {e}") from None
