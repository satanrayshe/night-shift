"""Model client behaviour that does not need the network."""
import json

import pytest

from nightshift.brain import llm as llm_mod
from nightshift.brain.llm import LLM, LLMUnavailable, canonical, similarity


def make(monkeypatch, tmp_path, mode, **env):
    monkeypatch.setenv("NS_LLM_MODE", mode)
    monkeypatch.setenv("NS_CASSETTE_DIR", str(tmp_path))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    recs = []
    return LLM(report=recs.append), recs


def test_off_mode_is_unavailable_and_reported(monkeypatch, tmp_path):
    l, recs = make(monkeypatch, tmp_path, "off")
    with pytest.raises(LLMUnavailable):
        l.ask("diagnose", "s", "p")
    assert recs and "disabled" in recs[0]["error"]


def test_simulated_429_backs_off_then_gives_up(monkeypatch, tmp_path):
    l, recs = make(monkeypatch, tmp_path, "live", NS_LLM_FAULT="429")
    with pytest.raises(LLMUnavailable) as e:
        l.ask("diagnose", "s", "p")
    assert "after 4 attempts" in str(e.value) and "429" in str(e.value) and recs[0]["attempts"] == 4


def test_live_mode_without_a_key_is_unavailable(monkeypatch, tmp_path):
    l, _ = make(monkeypatch, tmp_path, "live")
    with pytest.raises(LLMUnavailable):
        l.ask("diagnose", "s", "p")


def test_replay_matches_nearest_cassette_and_misses_below_the_floor(monkeypatch, tmp_path):
    l, recs = make(monkeypatch, tmp_path, "replay")
    recorded = "20 of 20 connections in use\nclient=worker state=idle in transaction\nERROR db error: too many clients"
    l._record("diagnose", canonical(recorded), json.dumps({"next": {"type": "escalate"}}))
    live = "19 of 20 connections in use\nclient=worker state=idle in transaction\nERROR db error: too many clients"
    assert l.ask("diagnose", "s", "prompt", match=live)["next"]["type"] == "escalate"
    assert recs[-1]["from_cassette"] and recs[-1]["similarity"] == 1.0
    with pytest.raises(LLMUnavailable) as e:
        l.ask("diagnose", "s", "prompt", match="payments upstream returned 503\nstatus page says partial outage")
    assert "cassette miss" in str(e.value)


def test_cassettes_never_contain_the_key(monkeypatch, tmp_path):
    l, _ = make(monkeypatch, tmp_path, "replay", GEMINI_API_KEY="k" * 40)
    l._record("diagnose", canonical("evidence"), "{}")
    assert "k" * 40 not in next(tmp_path.rglob("*.json")).read_text()


def test_canonical_masks_numbers_and_similarity_is_jaccard():
    assert canonical("at 18:31:02 pid=4412\n\n  value 0.97 ") == ["at #:#:# pid=#", "value #.#"]
    assert similarity(["a", "b"], ["a", "c"]) == pytest.approx(1 / 3)


def test_non_json_model_output_is_unavailable_not_a_guess():
    with pytest.raises(LLMUnavailable):
        llm_mod._parse("Sure! I think you should roll back.")
    assert llm_mod._parse('```json\n{"a": 1}\n```') == {"a": 1}
    with pytest.raises(LLMUnavailable):
        llm_mod._parse("[1, 2]")
