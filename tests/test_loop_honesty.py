"""I-13: loop honesty and cost. A run whose blockers all come from grounding escalates
after one critic pass; revise calls the model for semantic blockers when a provider is
configured (the offline mock keeps the deterministic revise); the exact CI reproduction
check applies only where the skill grounds CI or the intake declares a command."""

from __future__ import annotations

import json

from _helpers import ScriptedModel, make_settings

from adra.llm import MockChatModel
from adra.run import run_skill

_STALE = {
    "source_branch": "task/x", "target_branch": "develop",
    "git_fixture": {"behind": 12, "deletions": ["nb.py"], "renames": ["R\ta.yml\ta.yml.t"]},
    "bundle_fixture": {"stdout": "Error", "returncode": 1},
}
_CLEAN_GIT = {"git_fixture": {"behind": 0, "deletions": [], "renames": []}}


def _of(result, event_type):
    from adra.run import RunStore

    events = RunStore(result.record_path.parent).open(result.run_id).snapshot()
    return [ev for ev in events if ev.type == event_type]


def test_grounding_only_blockers_escalate_after_one_critic_pass(tmp_path) -> None:
    result = run_skill("pr_eval", _STALE, settings=make_settings(tmp_path, max_rounds=3))
    assert result.status == "escalated"
    assert len(result.state.critic_history) == 1
    assert _of(result, "revise") == []
    decided = _of(result, "run.decided")[0].payload
    assert "grounding" in decided.reason and decided.critic_passes == 1
    verdict = _of(result, "critic.verdict")[0].payload
    assert verdict.grounding_only and not verdict.clean


def test_revise_calls_the_model_for_semantic_blockers(tmp_path) -> None:
    critic_dirty = json.dumps({"clean": False, "blocking": [
        {"rubric_id": "convention_conformance", "message": "no precedent cited"}]})
    revised = json.dumps({"proposal": "Remove the dead file.", "rationale": "Precedent: "
                          "the same removal already exists in the repo history.",
                          "minimal_change": "delete one file", "dead_code_removed": ["x"],
                          "validation_command": "python -m pytest -q"})
    model = ScriptedModel({"critic": [critic_dirty], "revise": [revised]})
    result = run_skill("improve", {"context": "remove a dead test file"},
                       settings=make_settings(tmp_path), model=model)
    assert result.status == "accepted", result.error
    assert "revise" in model.nodes()
    revise = _of(result, "revise")
    assert len(revise) == 1 and revise[0].payload.mode == "model"
    assert result.state.draft["rationale"].startswith("Precedent")
    assert len(result.state.critic_history) == 2
    prompt = next(user for node, _, user in model.calls if node == "revise")
    assert "no precedent cited" in prompt


def test_unparseable_model_revision_falls_back_to_the_deterministic_revise(tmp_path) -> None:
    critic_dirty = json.dumps({"clean": False, "blocking": [
        {"rubric_id": "convention_conformance", "message": "no precedent"}]})
    model = ScriptedModel({"critic": [critic_dirty, critic_dirty], "revise": ["not json"]})
    result = run_skill("improve", {"context": "x"},
                       settings=make_settings(tmp_path, max_rounds=1), model=model)
    assert result.status == "escalated"
    revise = _of(result, "revise")
    assert revise[0].payload.mode == "deterministic"
    assert result.state.draft["_critic_unresolved"]


class _MockWithOneSemanticBlocker(MockChatModel):
    def __init__(self) -> None:
        self.critic_calls = 0
        self.nodes: list[str] = []

    def generate(self, system, user):
        from _helpers import node_of

        node = node_of(system, user)
        self.nodes.append(node)
        if node == "critic":
            self.critic_calls += 1
            if self.critic_calls == 1:
                return json.dumps({"clean": False, "blocking": ["needs a precedent"]})
        return super().generate(system, user)


def test_mock_lane_keeps_the_deterministic_revise(tmp_path) -> None:
    model = _MockWithOneSemanticBlocker()
    result = run_skill("improve", {"context": "x"}, settings=make_settings(tmp_path),
                       model=model)
    assert "revise" not in model.nodes
    revise = _of(result, "revise")
    assert len(revise) == 1 and revise[0].payload.mode == "deterministic"
    assert result.status == "accepted"


def test_pr_eval_can_be_accepted_without_a_declared_ci_command(tmp_path) -> None:
    result = run_skill("pr_eval", _CLEAN_GIT, settings=make_settings(tmp_path))
    assert result.status == "accepted"
    ids = [f.rubric_id for v in result.state.critic_history for f in v.blocking]
    assert "exact_ci_repro" not in ids


def test_pr_eval_grounds_a_declared_ci_command(tmp_path) -> None:
    ok = run_skill("pr_eval", {**_CLEAN_GIT, "ci_command": "python -m pytest -q",
                               "ci_fixture": {"stdout": "Ran 4 tests in 0.1s\nOK",
                                              "returncode": 0}},
                   settings=make_settings(tmp_path))
    assert ok.status == "accepted" and "ci_command" in ok.state.grounding
    unreproduced = run_skill("pr_eval", {**_CLEAN_GIT, "ci_command": "python -m pytest -q"},
                             settings=make_settings(tmp_path))
    assert unreproduced.status == "escalated"
    ids = [f.rubric_id for f in unreproduced.state.critic_history[-1].blocking]
    assert "exact_ci_repro" in ids


def test_code_review_still_requires_the_exact_ci_command(tmp_path) -> None:
    result = run_skill("code_review", {"diff": "+++ b/src/app.py\n+x = 1\n"},
                       settings=make_settings(tmp_path))
    assert result.status == "escalated"
    ids = [f.rubric_id for f in result.state.critic_history[-1].blocking]
    assert ids == ["exact_ci_repro"]
    assert len(result.state.critic_history) == 1  # a grounding blocker: no wasted rounds
