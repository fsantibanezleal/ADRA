"""I-14: critic precision. Model findings map to rubric ids and severities (unknown ids
are recorded as ``semantic`` with their text); the hard-floor pattern no longer flags
"likely", in agreement with the ``overclaim_language`` rubric item."""

from __future__ import annotations

import json
import re

from _helpers import ScriptedModel, make_settings

from adra import critic as critic_mod
from adra import rubric
from adra.config import Settings
from adra.state import RunState, Severity


def _state(skill: str = "code_review") -> RunState:
    return RunState(skill=skill, intake={}, draft="a benign english draft", grounding={})


def test_model_findings_map_to_rubric_ids_and_severities() -> None:
    reply = json.dumps({"clean": False, "notes": "n", "blocking": [
        {"rubric_id": "feature_self_activates", "message": "ships enabled: true",
         "location": "jobs/reconcile.yml:4", "evidence": "enabled: true"},
        {"rubric_id": "made_up_id", "message": "an odd thing"},
        "a plain string finding",
        {"rubric_id": "minimum_functional", "message": "filler block"},
    ]})
    verdict = critic_mod.criticize(ScriptedModel({"critic": [reply]}), _state(), Settings())
    by_message = {f.message: f for f in verdict.blocking}
    known = by_message["ships enabled: true"]
    item = rubric.get("feature_self_activates")
    assert known.rubric_id == item.id and known.severity == item.severity == Severity.BLOCKER
    assert known.category == item.category and known.location == "jobs/reconcile.yml:4"
    assert known.source == "critic-llm"
    unknown = by_message["an odd thing"]
    assert unknown.rubric_id == "semantic" and unknown.category == "semantic"
    assert unknown.severity == Severity.MAJOR and "made_up_id" in unknown.evidence
    plain = by_message["a plain string finding"]
    assert plain.rubric_id == "semantic" and plain.severity == Severity.MAJOR
    # a non-blocking rubric item is kept as an advisory, never as a blocker
    assert "filler block" not in by_message
    assert [a.rubric_id for a in verdict.advisories] == ["minimum_functional"]
    assert verdict.blocking[0].severity == Severity.BLOCKER  # ranked most severe first


def test_legacy_string_findings_still_block() -> None:
    reply = '{"clean": false, "blocking": ["A"], "notes": ""}'
    verdict = critic_mod.criticize(ScriptedModel({"critic": [reply]}), _state("improve"))
    assert "A" in verdict.messages and not verdict.clean


def test_hard_floor_no_longer_flags_likely() -> None:
    assert critic_mod._UNVERIFIED_RE.search("The regression is likely in the parser.") is None
    assert critic_mod._UNVERIFIED_RE.search("It is probably the cache.") is not None


def test_hard_floor_agrees_with_the_overclaim_language_item() -> None:
    item = rubric.get("overclaim_language")
    framing = re.search(r"frame as (.+?) with", item.method).group(1)
    words = [w.strip() for w in framing.split("/")]
    assert {"likelihood", "risk", "recommendation"} <= set(words)
    for word in [*words, "likely"]:
        sentence = f"The failure has a {word} framing; it is likely caused by the cache."
        assert critic_mod._UNVERIFIED_RE.search(sentence) is None, word


def test_prompt_block_names_the_rubric_ids() -> None:
    block = rubric.prompt_block("pr_eval")
    for item in rubric.for_skill("pr_eval"):
        assert f"`{item.id}`" in block


def test_critic_verdict_events_carry_rubric_ids_and_severities(tmp_path) -> None:
    from adra.run import PullRequestSource, run_skill

    collected: list = []
    run_skill("code_review", settings=make_settings(tmp_path),
              source=PullRequestSource(number=101, binding={"provider": "emulator"}),
              on_event=collected.append)
    verdicts = [ev for ev in collected if ev.type == "critic.verdict"]
    blocking = verdicts[-1].payload.blocking
    ids = {f.rubric_id for f in blocking}
    assert {"language_leak", "zero_tests_no_data", "test_discoverability"} <= ids
    assert all(f.severity in ("blocker", "major") for f in blocking)


def test_grounding_findings_carry_rubric_ids() -> None:
    from adra.tools import git_tools, lang_tools

    r = git_tools.merge_base_health(None, "x", fixture={
        "behind": 2, "deletions": ["a.py"], "renames": ["R\ta.yml\ta.yml.t"]})
    assert {f.rubric_id for f in r.findings} == {
        "stale_merge_base", "destructive_deletions", "dropped_bundle_resource"}
    leak = lang_tools.scan_language("Co-Authored-By: someone")
    assert {f.rubric_id for f in leak.findings} == {"language_leak"}
