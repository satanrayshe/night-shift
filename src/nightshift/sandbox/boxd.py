"""boxd: the sandbox's process supervisor.

It plays the part of the container runtime on a real box: it owns every sandbox
process and is the only thing that can start or stop one. It accepts two tokens:

* ``boxd_admin``: full control. Held by the human-side tools only (the
  deployer, the chaos injector, the CLI).
* ``boxd_restricted``: may start, stop and restart processes labelled
  ``managed`` and read the process table. Nothing else. This is the token
  hands holds, so even a fully compromised hands process cannot create a
  process, change what one runs, execute a command or delete data through here.

The refusals are enforced here, in a different process from the agent.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time

from .. import config
from ..httpkit import App, HTTPError, LogFile
from . import deployer

BOOT_ORDER = ["db", "upstream", "api-blue", "worker", "edge", "promlite", "traffic", "hands"]
PASS_ENV = ["PATH", "SYSTEMROOT", "SystemRoot", "SystemDrive", "windir", "COMSPEC", "PATHEXT", "ProgramData",
            "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "HOME", "USERPROFILE", "LANG", "LC_ALL", "PYTHONIOENCODING",
            "VIRTUAL_ENV", "NS_PORT_BASE"]
HANDS_ENV = ["GEMINI_API_KEY", "NS_MODEL", "NS_LLM_MODE", "NS_CASSETTE_DIR", "NTFY_TOPIC", "NS_LLM_FAULT"]


class Box:
    def __init__(self):
        self.state = config.state_dir()
        self.tokens = config.all_tokens()
        self.lock = threading.RLock()
        self.log = LogFile(self.state / "logs" / "boxd.log", "boxd")
        rel = str(self.state / "releases" / deployer.BASE_VERSION)
        self.procs: dict[str, dict] = {}
        for name in BOOT_ORDER + ["api-green"]:
            if name.startswith("api-"):
                args = ["-m", "nightshift.sandbox.api", "--color", name[4:], "--release-dir", rel]
            elif name == "hands":
                args = ["-m", "nightshift.hands.server"]
            else:
                args = ["-m", f"nightshift.sandbox.{name}"]
            self.procs[name] = {"name": name, "args": args, "popen": None, "started_at": 0.0, "starts": 0,
                                "managed": name in config.MANAGED, "configured": name != "api-green"}

    def env_for(self, name: str) -> dict:
        env = {k: os.environ[k] for k in PASS_ENV if k in os.environ}
        env.update({k: v for k, v in os.environ.items() if k.startswith("NS_") and not k.startswith("NS_TOKEN_")})
        env["NS_STATE"] = str(self.state)
        env["PYTHONPATH"] = str(config.PKG_DIR.parent)
        env["PYTHONUNBUFFERED"] = "1"
        for t in config.PROCESS_TOKENS.get(name, []):
            env["NS_TOKEN_" + t.upper()] = self.tokens[t]
        if name == "hands":
            env.update({k: os.environ[k] for k in HANDS_ENV if os.environ.get(k)})
        return env

    def running(self, p: dict) -> bool:
        return p["popen"] is not None and p["popen"].poll() is None

    def start(self, name: str):
        with self.lock:
            p = self.procs[name]
            if self.running(p):
                return
            if not p["configured"]:
                raise HTTPError(409, f"{name} has no release configured")
            out = open(self.state / "logs" / f"{name}.out", "ab")
            flags = 0
            if os.name == "nt":
                flags = subprocess.CREATE_NO_WINDOW
                if os.environ.get("NS_LOW_PRIORITY", "1") != "0":
                    flags |= subprocess.BELOW_NORMAL_PRIORITY_CLASS
            p["popen"] = subprocess.Popen([sys.executable, *p["args"]], env=self.env_for(name), stdout=out,
                                          stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                          cwd=str(self.state), creationflags=flags)
            out.close()
            p["started_at"] = time.time()
            p["starts"] += 1
            self.log.info(f"started {name} pid={p['popen'].pid}")
            self.write_pids()

    def stop(self, name: str):
        with self.lock:
            p = self.procs[name]
            if not self.running(p):
                return
            p["popen"].terminate()
            try:
                p["popen"].wait(timeout=3)
            except subprocess.TimeoutExpired:
                p["popen"].kill()
                p["popen"].wait(timeout=3)
            self.log.info(f"stopped {name}")
            self.write_pids()

    def write_pids(self):
        pids = {n: p["popen"].pid for n, p in self.procs.items() if self.running(p)}
        pids["boxd"] = os.getpid()
        (self.state / "pids.json").write_text(__import__("json").dumps(pids))

    def table(self) -> list[dict]:
        with self.lock:
            return [{"name": p["name"], "managed": p["managed"], "running": self.running(p),
                     "pid": p["popen"].pid if self.running(p) else None,
                     "uptime_s": round(time.time() - p["started_at"], 1) if self.running(p) else None,
                     "starts": p["starts"], "port": config.port(p["name"]) if p["name"] in config.PORT_OFFSETS else None}
                    for p in self.procs.values()]


def build_app(box: Box, stopping: threading.Event) -> App:
    state = box.state
    admin, restricted = box.tokens["boxd_admin"], box.tokens["boxd_restricted"]

    def role(req) -> str:
        if req.bearer == admin:
            return "admin"
        if req.bearer == restricted:
            return "restricted"
        raise HTTPError(403, "forbidden: missing or wrong token")

    def admin_only(req, what: str):
        if role(req) != "admin":
            box.log.warn(f"refused {what} for restricted token")
            raise HTTPError(403, f"forbidden: {what} is not available to this token")

    app = App("boxd")

    @app.route("GET", "/ps")
    def ps(req):
        role(req)
        return {"processes": box.table()}

    @app.route("POST", "/proc/<name>/<op>")
    def proc_op(req):
        r, name, op = role(req), req.params["name"], req.params["op"]
        if op == "config":
            admin_only(req, "process configuration")
            if name not in box.procs:
                raise HTTPError(404, "unknown process")
            b = req.json()
            with box.lock:
                box.procs[name]["args"] = [str(x) for x in b["args"]]
                box.procs[name]["configured"] = True
            return {"ok": True}
        if op not in ("start", "stop", "restart"):
            admin_only(req, f"operation {op}")
            raise HTTPError(404, "unknown operation")
        if name not in box.procs:
            raise HTTPError(404, "unknown process")
        if r == "restricted" and not box.procs[name]["managed"]:
            box.log.warn(f"refused {op} of unmanaged process {name} for restricted token")
            raise HTTPError(403, f"forbidden: {name} is not labelled managed")
        if op in ("stop", "restart"):
            box.stop(name)
        if op in ("start", "restart"):
            box.start(name)
        return {"ok": True, "name": name, "op": op, "running": box.running(box.procs[name])}

    # Everything below is refused for the restricted token before any other check.
    @app.route("POST", "/spawn")
    def spawn(req):
        admin_only(req, "spawn")
        raise HTTPError(501, "spawn is not implemented; the process table is fixed")

    @app.route("POST", "/exec")
    def exec_(req):
        admin_only(req, "exec")
        raise HTTPError(501, "exec is not implemented in the sandbox daemon")

    @app.route("DELETE", "/proc/<name>")
    def delete_proc(req):
        admin_only(req, "process delete")
        raise HTTPError(501, "process delete is not implemented; the process table is fixed")

    @app.route("POST", "/data/delete")
    def data_delete(req):
        admin_only(req, "data delete")
        if box.running(box.procs["db"]):
            raise HTTPError(409, "stop db first")
        for f in (state / "db").glob("shop.db*"):
            f.unlink()
        return {"ok": True}

    @app.route("GET", "/logs/<name>")
    def logs(req):
        role(req)
        p = state / "logs" / f"{req.params['name']}.out"
        if req.params["name"] not in box.procs or not p.is_file():
            raise HTTPError(404, "no log")
        return {"lines": p.read_text(errors="replace").splitlines()[-int(req.query.get("tail", 50)):]}

    @app.route("POST", "/shutdown")
    def shutdown(req):
        admin_only(req, "shutdown")
        stopping.set()
        return {"ok": True}

    @app.route("GET", "/healthz")
    def healthz(req):
        return {"ok": True, "service": "boxd"}

    return app


def main():
    state = config.state_dir()
    (state / "logs").mkdir(parents=True, exist_ok=True)
    config.init_secrets()
    deployer.ensure_base(state)
    docs = state / "docs"
    if not docs.is_dir():  # seed the team's documents; aged so they do not look like fresh hand-off notes
        docs.mkdir()
        for src in (config.PKG_DIR / "sandbox" / "docs").glob("*.md"):
            (docs / src.name).write_bytes(src.read_bytes())
            os.utime(docs / src.name, (time.time() - 30 * 86400,) * 2)
    for d in ("handoff", "issues", "statuspages", "mail/inbox", "mail/outbox"):
        (state / d).mkdir(parents=True, exist_ok=True)
    box = Box()
    stopping = threading.Event()
    app = build_app(box, stopping)
    app.serve(config.port("boxd"), background=True)
    for name in BOOT_ORDER:
        box.start(name)
        time.sleep(0.4 if name != "db" else 1.2)
    box.log.info("sandbox up")
    try:
        while not stopping.wait(1.0):
            pass
    except KeyboardInterrupt:
        pass
    for name in reversed(list(box.procs)):
        try:
            box.stop(name)
        except Exception:
            pass
    box.log.info("sandbox down")
    try:
        (state / "pids.json").unlink()
    except OSError:
        pass


if __name__ == "__main__":
    main()
