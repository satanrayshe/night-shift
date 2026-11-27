"""Shared configuration: ports, state paths, tokens and .env loading.

Everything the sandbox writes at runtime lives under one state directory
(``.nightshift/`` in the current directory, or ``NS_STATE``). Nothing in it is
committed.
"""
from __future__ import annotations

import json
import os
import secrets
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parent

# name -> offset from the port base
PORT_OFFSETS = {
    "edge": 0,
    "api-blue": 1,
    "api-green": 2,
    "worker": 3,
    "upstream": 4,
    "db": 5,
    "promlite": 6,
    "traffic": 7,
    "boxd": 8,
    "hands": 10,
}

# Processes the agent may start, stop or restart. Everything else is out of reach.
MANAGED = {"api-blue", "api-green", "worker"}

TOKEN_NAMES = [
    "boxd_admin",       # deployer and chaos only
    "boxd_restricted",  # hands: start/stop/restart of managed processes
    "edge_admin",       # switch the edge upstream
    "api_admin",        # feature flags
    "db_app",           # shop API and worker
    "db_monitor",       # read-only activity/statement views
    "db_admin",         # chaos only
    "upstream_admin",   # chaos only
    "operator",         # local operator: resume after a kill
    "hands_internal",   # promlite -> hands webhook
]


def load_dotenv(path: str | os.PathLike = ".env") -> None:
    """Minimal .env reader. Existing environment variables win."""
    p = Path(path)
    if not p.is_file():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and v and k not in os.environ:
            os.environ[k] = v


def state_dir() -> Path:
    return Path(os.environ.get("NS_STATE") or (Path.cwd() / ".nightshift")).resolve()


def port_base() -> int:
    return int(os.environ.get("NS_PORT_BASE") or 18080)


def port(name: str) -> int:
    return port_base() + PORT_OFFSETS[name]


def url(name: str, path: str = "") -> str:
    return f"http://127.0.0.1:{port(name)}{path}"


def secrets_path() -> Path:
    return state_dir() / "secrets.json"


def init_secrets(force: bool = False) -> dict:
    """Create per-session random tokens. They never leave the state directory."""
    p = secrets_path()
    if p.is_file() and not force:
        return json.loads(p.read_text())
    p.parent.mkdir(parents=True, exist_ok=True)
    data = {name: secrets.token_urlsafe(24) for name in TOKEN_NAMES}
    p.write_text(json.dumps(data, indent=1))
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return data


def token(name: str) -> str:
    """Tokens are handed to each process through its environment by boxd."""
    v = os.environ.get("NS_TOKEN_" + name.upper())
    if v:
        return v
    raise KeyError(f"token {name} not available to this process")


def all_tokens() -> dict:
    """Only for the operator-side tools (cli, deployer, chaos, boxd)."""
    return json.loads(secrets_path().read_text())


# Which tokens each sandbox process receives. hands gets no admin token of any kind.
PROCESS_TOKENS = {
    "edge": ["edge_admin"],
    "api-blue": ["api_admin", "db_app"],
    "api-green": ["api_admin", "db_app"],
    "worker": ["db_app"],
    "upstream": ["upstream_admin"],
    "db": ["db_app", "db_monitor", "db_admin"],
    "promlite": ["hands_internal"],
    "traffic": [],
    "hands": ["boxd_restricted", "edge_admin", "api_admin", "db_monitor", "operator", "hands_internal"],
}


def tunables() -> dict:
    """Timing knobs. Sandbox defaults are short so a run fits in a few minutes."""
    e = os.environ.get
    return {
        "scrape_s": float(e("NS_SCRAPE_S", 2)),
        "alert_for_s": float(e("NS_ALERT_FOR_S", 8)),
        "arming_s": float(e("NS_ARMING_S", 3)),
        "verify_window_s": float(e("NS_VERIFY_WINDOW_S", 30)),
        "verify_timeout_s": float(e("NS_VERIFY_TIMEOUT_S", 90)),
        "green_min_s": float(e("NS_GREEN_MIN_S", 60)),
        "watch_max_s": float(e("NS_WATCH_MAX_S", 300)),
        "incident_deadline_s": float(e("NS_INCIDENT_DEADLINE_S", 420)),
        "lease_ttl_s": float(e("NS_LEASE_TTL_S", 600)),
    }
