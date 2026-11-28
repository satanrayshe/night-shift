"""End-to-end checks against the real process sandbox. Slow, so opt in:

    NS_RUN_SANDBOX_TESTS=1 python -m pytest tests/test_sandbox_integration.py -q

Starts the sandbox in a temporary state directory on its own port block with
the model switched off, so every incident takes the degraded path (baseline,
then a page). No API key is used.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = [pytest.mark.sandbox,
              pytest.mark.skipif(os.environ.get("NS_RUN_SANDBOX_TESTS") != "1", reason="set NS_RUN_SANDBOX_TESTS=1 to run")]

SRC = str(Path(__file__).resolve().parents[1] / "src")
# bad_deploy goes last: with the model off and a release that is not yet in the green ledger nothing rolls it
# back, so the box stays broken afterwards (which is the correct, escalated outcome).
FAULTS = ["worker_pool_leak", "flag_misfire", "upstream_outage", "slow_query", "unknown", "bad_deploy"]


@pytest.fixture(scope="module")
def box(tmp_path_factory):
    state = tmp_path_factory.mktemp("ns-state")
    env = dict(os.environ, NS_STATE=str(state), NS_PORT_BASE="18480", PYTHONPATH=SRC)
    env.pop("GEMINI_API_KEY", None)

    def cli(*args, timeout=120):
        return subprocess.run([sys.executable, "-m", "nightshift", *args], env=env, capture_output=True, text=True, timeout=timeout)

    up = cli("up", "MODE=off")
    assert "sandbox up" in up.stdout, up.stdout + up.stderr
    yield state, cli
    cli("down")


def wait_for(fn, timeout):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(1)
    return None


@pytest.mark.parametrize("fault", FAULTS)
def test_each_fault_opens_an_incident_and_pages_within_30s(box, fault):
    state, cli = box
    cli("heal")
    assert wait_for(lambda: "firing: none" in cli("status").stdout, 90), "box did not settle"
    outbox = state / "mail" / "outbox"
    before = set(outbox.iterdir())
    t0 = time.time()
    assert "injected" in cli("break", f"FAULT={fault}", "SEED=5").stdout
    new = wait_for(lambda: set(outbox.iterdir()) - before, 45)
    took = time.time() - t0
    assert new, f"{fault}: no page within 45 s"
    assert took <= 30 + (10 if fault == "worker_pool_leak" else 0), f"{fault}: page took {took:.0f}s"  # the leak ships a release first
    text = next(iter(new)).read_text()
    assert "To: oncall@shop.example.test" in text and "Human inputs during this incident: 0" in text


def test_every_incident_trace_verifies_and_no_secret_is_in_it(box):
    state, cli = box
    secrets = json.loads((state / "secrets.json").read_text()).values()
    runs = [p for p in (state / "traces").iterdir() if p.name.startswith("INC-")]
    assert runs
    for run in runs:
        assert "OK" in cli("verify", str(run)).stdout
        blob_text = "".join(p.read_text(encoding="utf-8", errors="replace") for p in (run / "blobs").iterdir())
        blob_text += (run / "events.jsonl").read_text(encoding="utf-8")
        assert not [s for s in secrets if s in blob_text]


def test_stop_halts_and_only_local_resume_restarts(box):
    state, cli = box
    assert "HALTED" in cli("stop").stdout
    assert "HALTED" in cli("status").stdout
    assert "RUNNING" in cli("resume").stdout
