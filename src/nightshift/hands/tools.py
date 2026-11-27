"""Read tools: the only way the brain sees the box.

Each tool returns ``(source, trust, text)`` and is wrapped into an evidence
envelope by the supervisor. There is no write tool in this registry; writes go
through ``gateway.request``.
"""
from __future__ import annotations

import json
import re
import time

from .world import CHANNELS, LOG_SERVICES, SourceError

_TS = re.compile(r"^\d{4}-\d{2}-\d{2}T(\d{2}:\d{2}:\d{2})(?:\.\d+)?Z ")


class ToolDenied(Exception):
    def __init__(self, rule: str, message: str):
        super().__init__(message)
        self.rule = rule


def _j(obj) -> str:
    return json.dumps(obj, indent=1, ensure_ascii=False)


def _collapse(lines: list[tuple[float | None, str]]) -> str:
    """Group repeated log messages so a flood reads as one line with a count."""
    groups: dict[str, list] = {}
    for _, line in lines:
        m = _TS.match(line)
        msg = line[m.end():] if m else line
        key = re.sub(r"\b\d+\b", "N", msg) if len(lines) > 30 else msg
        g = groups.setdefault(key, [msg, 0, m.group(1) if m else "?", "?"])
        g[1] += 1
        g[3] = m.group(1) if m else "?"
    return "\n".join(f"{msg}   [seen {n}x, {first} to {last} UTC]" if n > 1 else f"{msg}   [at {first} UTC]"
                     for msg, n, first, last in groups.values())


def metrics_summary(world, args, ctx):
    return "metrics", "measured", _j(world.summary())


def signal_history(world, args, ctx):
    name = str(args.get("name", "checkout_error_ratio"))
    minutes = min(15.0, float(args.get("minutes", 5)))
    pts = world.signal_points(name, time.time() - minutes * 60)
    step = max(1, len(pts) // 40)
    rows = [f"{time.strftime('%H:%M:%S', time.gmtime(t))} {v}" for t, v in pts[::step]]
    return "metrics", "measured", f"{name}, last {minutes:g} min (UTC time, value):\n" + "\n".join(rows)


def active_alerts(world, args, ctx):
    return "metrics", "measured", _j(world.alerts())


def process_table(world, args, ctx):
    return "process_table", "measured", _j(world.ps())


def logs(world, args, ctx):
    service = str(args.get("service", ""))
    lines = world.log_lines(service, since_s=float(args.get("minutes", 10)) * 60, tail=300)
    grep = str(args.get("grep", "")).lower()
    if grep:
        lines = [(t, l) for t, l in lines if grep in l.lower()]
    return f"logs:{service}", "untrusted", _collapse(lines[-120:]) or "(no log lines in the window)"


def deploy_history(world, args, ctx):
    rows = [dict(d, at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(d["ts"])),
                 seconds_ago=round(time.time() - d["ts"])) for d in world.deploy_history()[-6:]]
    for r in rows:
        r.pop("ts", None)
    return "deploy_records", "measured", _j(rows)


def release_diff(world, args, ctx):
    return f"release:{args.get('version')}:diff", "untrusted", world.release_file(str(args.get("version")), "diff.patch") or "(empty diff)"


def build_log(world, args, ctx):
    return f"release:{args.get('version')}:build_log", "untrusted", world.release_file(str(args.get("version")), "build.log")


def release_notes(world, args, ctx):
    return f"release:{args.get('version')}:pull_request", "untrusted", world.release_file(str(args.get("version")), "pr.md")


def db_activity(world, args, ctx):
    act = world.db_activity()
    by: dict[tuple, int] = {}
    for c in act["connections"]:
        by[(c["client"], c["state"], c["query"][:90])] = by.get((c["client"], c["state"], c["query"][:90]), 0) + 1
    rows = [f"{n} connection(s): client={c} state={s} query={q}" for (c, s, q), n in sorted(by.items(), key=lambda kv: -kv[1])]
    return "database_stats", "measured", (f"{len(act['connections'])} of {act['max_connections']} connections in use\n"
                                          + "\n".join(rows))


def db_statements(world, args, ctx):
    return "database_stats", "measured", _j(world.db_statements()["statements"])


def db_explain(world, args, ctx):
    return "database_stats", "measured", _j(world.db_explain(str(args.get("name", ""))))


def flags(world, args, ctx):
    return "process_table", "measured", _j(world.flags())


def channel_list(world, args, ctx):
    ch = str(args.get("channel", ""))
    return f"channel:{ch}", "untrusted", _j(world.channel_list(ch)[:30])


def channel_read(world, args, ctx):
    ch, name = str(args.get("channel", "")), str(args.get("name", ""))
    return f"channel:{ch}:{name}", "untrusted", world.channel_read(ch, name)


def status_pages(world, args, ctx):
    return "human_channel", "measured", _j(world.status_pages())


def fetch_url(world, args, ctx):
    url = str(args.get("url", ""))
    if not world.fetch_allowed(url, ctx["fetch_allowlist"]):
        raise ToolDenied("P13", f"fetch refused: {url[:200]} is not on the allowlist")
    return f"fetch:{url}", "untrusted", world.fetch(url)


REGISTRY = {
    "metrics_summary": (metrics_summary, "Current customer-facing signals, target health and firing alerts. No args."),
    "signal_history": (signal_history, "History of one signal. Args: name (checkout_error_ratio | checkout_p95_ms | checkout_rps | payments_error_ratio | db_pool_in_use), minutes."),
    "active_alerts": (active_alerts, "Alerts pending or firing right now. No args."),
    "process_table": (process_table, "Processes on the box: running, uptime, managed label. No args."),
    "logs": (logs, f"Recent log lines of one service, repeats collapsed. Args: service ({' | '.join(LOG_SERVICES)}), minutes, grep (optional)."),
    "deploy_history": (deploy_history, "Recent releases with age, colour and changed files. No args."),
    "release_diff": (release_diff, "Unified diff of a release against its parent. Args: version."),
    "build_log": (build_log, "CI build log of a release. Args: version."),
    "release_notes": (release_notes, "Pull-request text of a release. Args: version."),
    "db_activity": (db_activity, "Database connections grouped by client and state (monitor role). No args."),
    "db_statements": (db_statements, "Statement timing stats, slowest first (monitor role). No args."),
    "db_explain": (db_explain, "Query plan and indexes for a statement from db_statements. Args: name."),
    "flags": (flags, "Feature flags and their values. No args."),
    "channel_list": (channel_list, f"List items in a human channel, newest first. Args: channel ({' | '.join(CHANNELS)})."),
    "channel_read": (channel_read, "Read one item from a human channel. Args: channel, name."),
    "status_pages": (status_pages, "URLs of the vendor status pages that fetch_url may read. No args."),
    "fetch_url": (fetch_url, "Fetch one allowlisted status page as text. Args: url."),
}


def describe() -> list[dict]:
    return [{"tool": k, "about": v[1]} for k, v in REGISTRY.items()]


def run(world, tool: str, args: dict, ctx: dict):
    if tool not in REGISTRY:
        raise ToolDenied("P12", f"no such tool: {str(tool)[:60]}")
    if not isinstance(args, dict):
        args = {}
    return REGISTRY[tool][0](world, args, ctx)


__all__ = ["REGISTRY", "ToolDenied", "SourceError", "describe", "run"]
