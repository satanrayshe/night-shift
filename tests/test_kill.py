"""Kill switch: one action stops everything; pending calls are cancelled, not finished."""
import threading
import time

from conftest import saturate_pool


def test_kill_during_arming_cancels_the_write(sup, inc, world):
    sup.tun["arming_s"] = 3.0
    out = {}
    t = threading.Thread(target=lambda: out.update(sup.act(inc, "rollback_release", "api", "H1")))
    t.start()
    for _ in range(200):  # wait until the write is armed
        if any(c["status"] == "armed" for c in inc.pending):
            break
        time.sleep(0.01)
    assert inc.pending and inc.pending[-1]["status"] == "armed"
    res = sup.kill("test")
    t.join(5)
    assert res["state"] == "HALTED" and res["latency_ms"] < 1000
    assert world.writes == []                      # the armed call never reached the box
    assert out["status"] == "cancelled" and not out["executed"]
    assert any(c["what"] == "armed write" and "cancelled" in c["status"] for c in res["cancelled"])
    assert inc.state == "KILLED" and inc.lease.revoked
    kinds = [(r["kind"], r["summary"]) for r in __import__("nightshift.audit", fromlist=["x"]).read_events(inc.audit.dir)]
    assert any(k == "result" and s.startswith("CANCELLED") for k, s in kinds)
    assert any(k == "kill" for k, _ in kinds)


def test_after_kill_everything_is_refused_until_local_resume(sup, inc, world):
    sup.kill("test")
    saturate_pool(world)
    r = sup.gateway.request(inc, "restart_worker", "worker", hypothesis_id="H1")
    assert r["denied_by"] == "KILL" and not world.writes
    assert sup.tool(inc, "metrics_summary", {})["denied"]
    assert not sup.hold(inc, "H1", "x")["ok"]


def test_alert_while_halted_is_paged_not_handled(sup, world):
    from conftest import ALERT
    sup.kill("test")
    sup.on_alert({"alerts": [dict(ALERT)]})
    i = sup.latest()
    assert i.state == "ESCALATED" and i.lease.revoked and not world.writes
    assert any(p["kind"] == "escalation" for p in i.pages)


def test_halt_survives_restart(sup, tmp_path, world):
    from nightshift.hands.supervisor import Supervisor
    sup.kill("test")
    again = Supervisor(state=tmp_path, world=world, tun=sup.tun, start_threads=False)
    assert again.halted


def test_kill_stops_verification_without_declaring_recovery(sup, inc, world):
    saturate_pool(world)
    sup.tun["verify_timeout_s"] = 30
    out = {}
    t = threading.Thread(target=lambda: out.update(sup.act(inc, "restart_worker", "worker", "H1")))
    t.start()
    for _ in range(300):
        if inc.state == "VERIFYING":
            break
        time.sleep(0.01)
    sup.kill("test")
    t.join(5)
    assert not t.is_alive() and inc.state == "KILLED"
    assert world.writes == [("proc", "restart", "worker")]  # committed before the kill: recorded, not undone
    assert "verify" not in out or not out["verify"]["ok"]
