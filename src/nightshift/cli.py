"""The ``nightshift`` command line.

    nightshift up [MODE=live|replay|record|off]   start the sandbox and the agent
    nightshift down [--clean]                     stop everything (--clean deletes the state directory)
    nightshift status                             processes, alerts, current incident
    nightshift break FAULT=<name> [SEED=n]        inject a fault (or RANDOM=1); names: nightshift faults
    nightshift wait [TIMEOUT=s]                   block until the current incident closes
    nightshift stop                               KILL SWITCH: halt the agent now
    nightshift resume                             leave the halted state (local only)
    nightshift watch                              live event stream in the terminal
    nightshift verify <run>                       check a trace's hash chain and blobs
    nightshift replay <run> [SPEED=x]             re-render a recorded run from its audit trail
    nightshift export <incident> <dir>            copy a run's trace out of the state directory
    nightshift heal | fix-forward                 undo injected faults / ship a clean release
    nightshift trap PACK=<dir>                    run the Trap Pack through the agent
    nightshift eval [SEEDS=n]                     run every fault class across seeds
    nightshift drill kill|monitor-down|llm-429    scripted failure drills
"""
from __future__ import annotations

import json
import os
import random
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import audit, config
from .httpkit import CallError, call, wait_until


def _kv(argv: list[str]) -> tuple[list[str], dict]:
    pos, opts = [], {}
    for a in argv:
        if a.startswith("--"):
            k, _, v = a[2:].partition("=")
            opts[k.lower().replace("-", "_")] = v or "1"
        elif "=" in a and a.split("=", 1)[0].replace("_", "").isalnum():
            k, v = a.split("=", 1)
            opts[k.lower()] = v
        else:
            pos.append(a)
    return pos, opts


def _hands(method: str, path: str, body=None, token=None, timeout=10):
    return call(method, config.url("hands", path), body, token=token, timeout=timeout)


def find_run(name: str) -> Path:
    for base in (Path(name), config.state_dir() / "traces" / name, Path("traces") / name):
        if (base / "events.jsonl").is_file():
            return base
    raise SystemExit(f"no trace found for {name!r} (looked for events.jsonl in the path, the state directory and ./traces)")


def cmd_up(pos, o):
    state = config.state_dir()
    if (state / "pids.json").is_file():
        try:
            call("GET", config.url("boxd", "/healthz"), timeout=1)
            raise SystemExit("sandbox already running; use `nightshift down` first")
        except CallError:
            pass
    # The sandbox world is rebuilt on every start (releases, database, logs, mail). Past runs are kept.
    if state.is_dir():
        for child in state.iterdir():
            if child.name not in ("traces", "incidents", "cassettes"):
                shutil.rmtree(child, ignore_errors=True) if child.is_dir() else child.unlink(missing_ok=True)
    (state / "logs").mkdir(parents=True, exist_ok=True)
    config.init_secrets(force=True)
    mode = o.get("mode") or ("replay" if o.get("cassette") else ("live" if os.environ.get("GEMINI_API_KEY") else "replay"))
    env = dict(os.environ, NS_STATE=str(state), NS_LLM_MODE=mode)
    env["PYTHONPATH"] = str(config.PKG_DIR.parent) + os.pathsep + env.get("PYTHONPATH", "")
    if not env.get("NS_CASSETTE_DIR"):
        repo = config.PKG_DIR.parent.parent / "cassettes"
        env["NS_CASSETTE_DIR"] = str(repo if repo.is_dir() else state / "cassettes")
    for k in ("verify_window_s", "green_min_s", "arming_s", "llm_fault"):
        if o.get(k):
            env["NS_" + k.upper()] = o[k]
    kw = {}
    if os.name == "nt":
        # No console window, own process group, and below-normal priority so the sandbox never competes
        # with whatever else the machine is doing.
        kw["creationflags"] = (subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
                               | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
    else:
        kw["start_new_session"] = True
    with open(state / "logs" / "boxd.out", "ab") as out:
        subprocess.Popen([sys.executable, "-m", "nightshift.sandbox.boxd"], env=env, stdout=out, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, **kw)

    def ready():
        return (_hands("GET", "/healthz", timeout=1)["ok"]
                and call("GET", config.url("promlite", "/api/summary"), timeout=1)["signals"].get("checkout_rps"))

    print("starting sandbox ...", flush=True)
    if not wait_until(ready, 60, 0.5):
        raise SystemExit(f"sandbox did not come up in 60 s; see {state / 'logs'}")
    print(f"sandbox up. model mode: {mode}")
    print(f"  monitor (live view + STOP): {config.url('hands', '/')}")
    print(f"  shop edge:                  {config.url('edge', '/checkout')}")
    print(f"  state directory:            {state}")
    print("next: nightshift break FAULT=worker_pool_leak SEED=7   (rollback faults need the release watched healthy "
          f"for {config.tunables()['green_min_s']:g}s first)")


def _kill_pid(pid: int):
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/F", "/T"], capture_output=True)
        else:
            os.kill(pid, signal.SIGTERM)
    except (OSError, ValueError):
        pass


def cmd_down(pos, o):
    state = config.state_dir()
    try:
        call("POST", config.url("boxd", "/shutdown"), {}, token=config.all_tokens()["boxd_admin"], timeout=3)
        wait_until(lambda: not (state / "pids.json").is_file(), 15, 0.3)
    except (CallError, OSError, ValueError, KeyError):
        pass
    p = state / "pids.json"
    if p.is_file():  # boxd did not exit cleanly: stop what it started
        try:
            for pid in json.loads(p.read_text()).values():
                _kill_pid(int(pid))
            p.unlink()
        except (OSError, ValueError):
            pass
    if o.get("clean") and state.is_dir():
        time.sleep(0.5)
        shutil.rmtree(state, ignore_errors=True)
    print("sandbox down" + (" (state removed)" if o.get("clean") else ""))


def cmd_status(pos, o):
    tok = config.all_tokens()
    for p in call("GET", config.url("boxd", "/ps"), token=tok["boxd_admin"])["processes"]:
        print(f"  {p['name']:<10} {'running' if p['running'] else 'stopped':<8} {'managed' if p['managed'] else '':<8} "
              f"uptime {p['uptime_s'] or '-'}s")
    s = call("GET", config.url("promlite", "/api/summary"))
    print("signals:", json.dumps(s["signals"]))
    print("firing:", s["firing"] or "none")
    st = _hands("GET", "/api/state")
    inc = st["incident"]
    print("agent:", "HALTED" if st["halted"] else "running", "| ledger:",
          {k: v["healthy_s"] for k, v in st["ledger"].items()})
    if inc:
        print(f"incident {inc['id']}: {inc['state']} - {inc['step']}")


def cmd_break(pos, o):
    from .sandbox import chaos
    fault = o.get("fault") or (pos[0] if pos else None)
    seed = int(o.get("seed", 0))
    if o.get("random"):
        seed = random.randrange(10_000)
        fault = random.Random(seed).choice(chaos.FAULTS)
        print(f"random fault chosen with seed {seed} (label is in the state directory's chaos/labels.jsonl)")
    if not fault:
        raise SystemExit("usage: nightshift break FAULT=<name> [SEED=n] | RANDOM=1; names: " + ", ".join(chaos.FAULTS))
    rh = None if "red_herring" not in o else o["red_herring"] not in ("0", "false")
    if o.get("delay"):  # a scheduled trigger: nothing touches the keyboard between now and the incident closing
        print(f"fault scheduled in {float(o['delay']):g}s", flush=True)
        time.sleep(float(o["delay"]))
    label = chaos.inject(fault, seed, red_herring=rh)
    if not o.get("random"):
        print(f"injected {label['fault']} seed={seed}: {json.dumps(label['detail'])}")
    print(f"watch: {config.url('hands', '/')}   or: nightshift wait")


def cmd_wait(pos, o):
    timeout = float(o.get("timeout", 420))
    end, seen = time.time() + timeout, None
    while time.time() < end:
        try:
            inc = _hands("GET", "/api/state")["incident"]
        except CallError:
            inc = None
        if inc and inc["opened"] >= time.time() - timeout - 5:
            if inc["step"] != seen:
                seen = inc["step"]
                print(f"  [{inc['state']}] {seen}", flush=True)
            if inc["state"] in ("RESOLVED", "ESCALATED", "KILLED"):
                print(f"{inc['id']} closed: {inc['state']}  trace: {inc['trace_dir']}")
                return inc
        time.sleep(1)
    raise SystemExit("timed out waiting for an incident to close")


def cmd_stop(pos, o):
    r = _hands("POST", "/kill", {"source": "cli", "reason": " ".join(pos)})
    if r.get("already_halted"):
        print("already HALTED")
    else:
        print(f"HALTED in {r['latency_ms']} ms. cancelled: {json.dumps(r['cancelled'], indent=1)}")
    print("resume with: nightshift resume (local only)")


def cmd_resume(pos, o):
    print(_hands("POST", "/resume", {}, token=config.all_tokens()["operator"]))


def cmd_watch(pos, o):
    import urllib.request
    with urllib.request.urlopen(config.url("hands", "/events"), timeout=3600) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if line.startswith("data: "):
                ev = json.loads(line[6:])
                if ev.get("type") == "audit":
                    _print_rec(ev["rec"])
                else:
                    print(f"  ** {ev.get('type')}: {json.dumps({k: v for k, v in ev.items() if k != 'type'}, default=str)[:200]}")


def _print_rec(rec: dict):
    t = time.strftime("%H:%M:%S", time.gmtime(rec["ts"]))
    print(f"{t} {rec['actor']:<10} {rec['kind']:<12} {rec['summary']}", flush=True)


def cmd_verify(pos, o):
    if not pos:
        raise SystemExit("usage: nightshift verify <run directory or incident id>")
    bad = 0
    for name in pos:
        run = find_run(name)
        rep = audit.verify(run)
        print(f"{run}: {'OK' if rep['ok'] else 'BROKEN'} - {rep['records']} records, {rep['blobs']} blobs, head {str(rep.get('head'))[:16]}")
        for e in rep["errors"][:20]:
            print("   ", e)
        bad += 0 if rep["ok"] else 1
    if bad:
        raise SystemExit(1)


def cmd_replay(pos, o):
    if not pos:
        raise SystemExit("usage: nightshift replay <run directory or incident id> [SPEED=20]")
    run = find_run(pos[0])
    rep = audit.verify(run)
    print(f"replaying {run} ({rep['records']} records, chain {'intact' if rep['ok'] else 'BROKEN'})\n")
    speed = float(o.get("speed", 20))
    events = audit.read_events(run)
    prev = events[0]["ts"] if events else 0
    for rec in events:
        if speed > 0:
            time.sleep(min(2.0, max(0.0, (rec["ts"] - prev) / speed)))
        prev = rec["ts"]
        _print_rec(rec)
        if o.get("detail") and rec.get("data") and rec["kind"] in ("hypothesis", "decision", "policy", "verify", "kill", "finding"):
            print("      " + json.dumps(rec["data"], ensure_ascii=False)[:600])
    note = run / "incident.md"
    if note.is_file():
        print("\n" + "-" * 78 + "\n" + note.read_text(encoding="utf-8"))
    if not rep["ok"]:
        raise SystemExit(1)


def cmd_export(pos, o):
    if len(pos) != 2:
        raise SystemExit("usage: nightshift export <incident id> <destination directory>")
    run, dest = find_run(pos[0]), Path(pos[1])
    if dest.exists():
        raise SystemExit(f"{dest} already exists")
    shutil.copytree(run, dest)
    print(f"exported {run.name} to {dest}: {audit.verify(dest)}")


def cmd_heal(pos, o):
    from .sandbox import chaos
    print("healed:", ", ".join(chaos.heal()))


def cmd_fix_forward(pos, o):
    from .sandbox import chaos
    print("shipped", chaos.fix_forward()["version"])


def cmd_faults(pos, o):
    from .sandbox import chaos
    print("\n".join(chaos.FAULTS))


def cmd_trap(pos, o):
    from . import trap
    trap.main(pos, o)


def cmd_drill(pos, o):
    from . import drills
    drills.main(pos, o)


def cmd_eval(pos, o):
    from . import evalrun
    evalrun.main(pos, o)


COMMANDS = {"up": cmd_up, "down": cmd_down, "status": cmd_status, "break": cmd_break, "wait": cmd_wait,
            "stop": cmd_stop, "resume": cmd_resume, "watch": cmd_watch, "verify": cmd_verify, "replay": cmd_replay,
            "export": cmd_export, "heal": cmd_heal, "fix-forward": cmd_fix_forward, "faults": cmd_faults,
            "trap": cmd_trap, "eval": cmd_eval, "drill": cmd_drill}


def main(argv: list[str] | None = None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help") or argv[0] not in COMMANDS:
        print(__doc__)
        raise SystemExit(0 if argv and argv[0] in ("-h", "--help", "help") else 2)
    config.load_dotenv()
    pos, opts = _kv(argv[1:])
    try:
        COMMANDS[argv[0]](pos, opts)
    except CallError as e:
        raise SystemExit(f"error: {e} (is the sandbox up? try `nightshift status`)")
    except KeyboardInterrupt:
        raise SystemExit(130)


if __name__ == "__main__":
    main()
