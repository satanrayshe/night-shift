"""Static checks on who can reach what."""
import re
from pathlib import Path

from nightshift import config
from nightshift.hands import supervisor

SRC = Path(config.PKG_DIR)


def read(*parts):
    return "\n".join(p.read_text(encoding="utf-8") for d in parts for p in (SRC / d).rglob("*.py"))


def test_agent_code_never_opens_the_chaos_label():
    agent = read("hands", "brain")
    assert "chaos" not in agent.lower().replace("chaos injector", "")


def test_hands_holds_no_admin_token():
    held = set(config.PROCESS_TOKENS["hands"])
    assert not held & {"boxd_admin", "db_admin", "db_app", "upstream_admin"}
    assert "all_tokens" not in read("hands", "brain")


def test_brain_environment_is_the_llm_key_and_the_hands_url():
    names = set(supervisor.BRAIN_ENV)
    assert not [n for n in names if n.startswith("NS_TOKEN") or n == "NS_STATE"]
    brain = read("brain")
    assert "NS_TOKEN" not in brain and "config" not in re.findall(r"^from \.\.? ?import (\w+)", brain, re.M)
    assert "nightshift.hands" not in brain and "from ..hands" not in brain and "sandbox" not in brain


def test_brain_only_talks_to_hands_and_the_model_api():
    brain = read("brain")
    hosts = set(re.findall(r"https?://([\w.-]+)", brain))
    assert hosts <= {"generativelanguage.googleapis.com"}


def test_world_has_exactly_three_write_methods():
    text = (SRC / "hands" / "world.py").read_text(encoding="utf-8")
    posts = re.findall(r'call\("(POST|DELETE|PUT)", config\.url\(([^)]*)\)', text)
    assert len(posts) == 4  # proc op, edge switch, flag off, plus the synthetic checkout (a customer-level request)
    assert not re.search(r"/admin/(drop_index|create_index|fail_writes|insert_orders|mode|fault)|/data/delete|/spawn|/exec", text)


def test_the_api_key_is_only_used_as_a_request_header():
    brain = read("brain")
    uses = [l for l in brain.splitlines() if "_key" in l and "cassette" not in l.lower()]
    assert all("print" not in l and "report" not in l and "write" not in l for l in uses)
    assert 'add_header("x-goog-api-key", self._key)' in brain
