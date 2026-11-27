"""The deployer: plays the team's CI/CD. Human-side tool, never used by the agent.

A release is a directory holding the shop's ``checkout.py`` and static files.
Shipping one copies the current release, applies a change, records the real
unified diff and a build log, starts it on the idle colour and switches the
edge to it. The previous release keeps running as the standby.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import py_compile
import shutil
import time
from pathlib import Path

from .. import config
from ..httpkit import call, wait_until

BASE_VERSION = "v2.3.0"
SRC = config.PKG_DIR / "sandbox" / "shop_src"


def _files(d: Path) -> dict[str, str]:
    return {str(p.relative_to(d)).replace("\\", "/"): p.read_text(encoding="utf-8")
            for p in sorted(d.rglob("*")) if p.is_file() and p.suffix in (".py", ".css")}


def history(state: Path) -> list[dict]:
    p = state / "deploys" / "history.jsonl"
    if not p.is_file():
        return []
    return [json.loads(l) for l in p.read_text().splitlines() if l.strip()]


def _append_history(state: Path, rec: dict):
    p = state / "deploys" / "history.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")


def _build(rel: Path, version: str, parent: str | None, n_files: int) -> tuple[bool, str]:
    lines = [f"[ci] build for {version} (parent {parent or 'none'})",
             f"[ci] step 1/3 checkout: {n_files} files"]
    ok = True
    try:
        py_compile.compile(str(rel / "checkout.py"), cfile=str(rel / "checkout.pyc"), doraise=True)
        (rel / "checkout.pyc").unlink(missing_ok=True)
        lines.append("[ci] step 2/3 compile: checkout.py ok")
    except py_compile.PyCompileError as e:
        ok = False
        lines.append(f"[ci] step 2/3 compile: FAILED {e.msg.strip().splitlines()[-1]}")
    digest = hashlib.sha256("".join(_files(rel).values()).encode()).hexdigest()[:16]
    lines.append(f"[ci] step 3/3 package: sha256:{digest}")
    lines.append("[ci] note: the smoke suite only compiles the handler; there is no checkout integration test")
    lines.append(f"[ci] result: {'success' if ok else 'failure'}")
    return ok, "\n".join(lines) + "\n"


def ensure_base(state: Path):
    rel = state / "releases" / BASE_VERSION
    if rel.is_dir():
        return
    rel.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(SRC, rel, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    _, log = _build(rel, BASE_VERSION, None, len(_files(rel)))
    (rel / "build.log").write_text(log)
    (rel / "diff.patch").write_text("")
    (rel / "pr.md").write_text("# Release v2.3.0\n\nBaseline release.\n")
    (rel / "manifest.json").write_text(json.dumps({"version": BASE_VERSION, "parent": None, "files_changed": [],
                                                   "created": time.time()}))
    (state / "edge.json").write_text(json.dumps({"color": "blue", "release": BASE_VERSION,
                                                 "port": config.port("api-blue"), "tls_expired": False}))
    _append_history(state, {"ts": time.time(), "version": BASE_VERSION, "parent": None, "color": "blue",
                            "files_changed": [], "title": "Baseline release", "author": "ci-bot", "build": "success"})


def next_version(state: Path) -> str:
    last = history(state)[-1]["version"]
    major, minor, patch = last.lstrip("v").split(".")
    return f"v{major}.{minor}.{int(patch) + 1}"


def ship(mutate, title: str, body: str = "", author: str = "dev-priya", build_log_extra: str = "",
         state: Path | None = None) -> dict:
    """Build a new release from the active one, start it on the idle colour, switch the edge."""
    state = state or config.state_dir()
    tok = config.all_tokens()
    edge = call("GET", config.url("edge", "/admin/upstream"), token=tok["edge_admin"])
    parent, version = edge["release"], next_version(state)
    idle = "green" if edge["color"] == "blue" else "blue"
    src, rel = state / "releases" / parent, state / "releases" / version
    shutil.copytree(src, rel, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "manifest.json", "build.log",
                                                            "diff.patch", "pr.md"))
    before = _files(rel)
    mutate(rel)
    after = _files(rel)
    changed = sorted(f for f in set(before) | set(after) if before.get(f) != after.get(f))
    diff = "".join("".join(difflib.unified_diff(before.get(f, "").splitlines(True), after.get(f, "").splitlines(True),
                                                 f"a/{f}", f"b/{f}")) for f in changed)
    ok, log = _build(rel, version, parent, len(after))
    (rel / "build.log").write_text(log + build_log_extra)
    (rel / "diff.patch").write_text(diff)
    (rel / "pr.md").write_text(f"# {title}\n\nAuthor: {author}\n\n{body}\n")
    (rel / "manifest.json").write_text(json.dumps({"version": version, "parent": parent, "files_changed": changed,
                                                   "created": time.time()}))
    name = f"api-{idle}"
    args = ["-m", "nightshift.sandbox.api", "--color", idle, "--release-dir", str(rel)]
    call("POST", config.url("boxd", f"/proc/{name}/config"), {"args": args}, token=tok["boxd_admin"])
    call("POST", config.url("boxd", f"/proc/{name}/restart"), {}, token=tok["boxd_admin"], timeout=15)

    def healthy():
        return call("GET", config.url(name, "/healthz"), timeout=1).get("release") == version

    if not wait_until(healthy, 15):
        raise RuntimeError(f"{name} did not become healthy on {version}")
    call("POST", config.url("edge", "/admin/upstream"), {"color": idle, "release": version, "by": "deployer"},
         token=tok["edge_admin"])
    rec = {"ts": time.time(), "version": version, "parent": parent, "color": idle, "files_changed": changed,
           "title": title, "author": author, "build": "success" if ok else "failure"}
    _append_history(state, rec)
    return rec
