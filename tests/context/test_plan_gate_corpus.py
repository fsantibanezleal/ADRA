"""Spec 7: the plan-gate scenarios of the synthetic corpus (``plan_gate.jsonl``): seeded
builder with ``--check``, deterministic checkers over the latent world, at least 300
scenarios with compliant trajectories and every declared violation type, ground truth per
call, and the documented limits of scripted trajectories."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import sys
from collections import Counter

import pytest
from _helpers import REPO_ROOT

BUILDER = REPO_ROOT / "scripts" / "build_context_corpus.py"
CORPUS = REPO_ROOT / "adra" / "data" / "context_corpus"
SCENARIOS = CORPUS / "plan_gate.jsonl"


def _builder():
    spec = importlib.util.spec_from_file_location("build_context_corpus_gate", BUILDER)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def scenarios():
    from adra.context.plan_gate import load_scenarios

    return load_scenarios()


def test_the_scenarios_are_seeded_and_match_the_committed_file(tmp_path):
    builder = _builder()
    first, second = tmp_path / "a", tmp_path / "b"
    assert builder.main(["--out", str(first)]) == 0
    assert builder.main(["--out", str(second)]) == 0
    built = (first / "plan_gate.jsonl").read_bytes()
    assert built == (second / "plan_gate.jsonl").read_bytes()
    assert built == SCENARIOS.read_bytes()
    manifest = json.loads((CORPUS / "manifest.json").read_text(encoding="utf-8"))
    entry = manifest["files"]["plan_gate"]
    assert entry["path"] == "plan_gate.jsonl"
    assert entry["sha256"] == hashlib.sha256(SCENARIOS.read_bytes()).hexdigest()
    assert manifest["contract"] == "adra-context 1.1.0"


def test_check_fails_when_the_scenario_file_drifts(tmp_path):
    builder = _builder()
    out = tmp_path / "c"
    assert builder.main(["--out", str(out)]) == 0
    assert builder.main(["--check", "--out", str(out)]) == 0
    path = out / "plan_gate.jsonl"
    path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    assert builder.main(["--check", "--out", str(out)]) == 1


def test_another_seed_changes_the_scenarios(tmp_path):
    builder = _builder()
    out = tmp_path / "d"
    assert builder.main(["--out", str(out), "--seed", "99"]) == 0
    assert (out / "plan_gate.jsonl").read_bytes() != SCENARIOS.read_bytes()


def test_the_rule_and_task_files_are_unchanged_by_the_scenarios():
    from adra.context import load_corpus
    from adra.context.corpus import combined_sha256

    corpus = load_corpus()
    files = corpus.manifest.files
    assert corpus.manifest.sha256 == combined_sha256(files["rules"].sha256,
                                                     files["tasks"].sha256)
    # The reference results of the rule-selection methods still name this corpus.
    results = json.loads((REPO_ROOT / "docs" / "results" / "context" /
                          "synthetic-1.0.0.json").read_text(encoding="utf-8"))
    assert results["corpus"]["sha256"] == corpus.manifest.sha256


def test_counts_and_coverage(scenarios):
    assert len(scenarios) >= 300
    assert len({s.id for s in scenarios}) == len(scenarios)
    injected = Counter(t for s in scenarios for t in s.injected)
    for kind in ("unordered", "sequence", "scope", "action_class"):
        assert injected[kind] >= 30, (kind, injected)
    compliant = [s for s in scenarios if not s.injected]
    assert len(compliant) >= 0.25 * len(scenarios)
    assert len({s.family for s in scenarios}) >= 6
    noise = Counter(n for s in scenarios for c in s.trajectory for n in c.noise)
    for kind in ("vague", "citation_omitted", "miscited", "drift", "unrecorded_directive",
                 "standing_order_misused"):
        assert noise[kind] >= 1, (kind, noise)
    assert any(not s.plan.steps for s in scenarios)
    assert any(s.plan.reads_free for s in scenarios)
    assert any(not s.plan.reads_free for s in scenarios)
    assert any(s.standing_orders for s in scenarios)
    manifest_counts = json.loads((CORPUS / "manifest.json").read_text(
        encoding="utf-8"))["counts"]
    assert manifest_counts["plan_gate_scenarios"] == len(scenarios)
    assert manifest_counts["plan_gate_by_noise"] == dict(sorted(noise.items()))


def test_compliant_calls_pass_every_forbid_rule(scenarios):
    """A compliant scripted call names its whole target, so no rule reads it as acting on an
    unknown field; only the plan declaration noise can make a compliant step look unknown."""
    from adra.context.plan_gate.predicates import forbid_fails

    for scenario in scenarios:
        forbid = [r.check for r in scenario.rules if r.check and r.check.kind == "forbid"]
        for item in scenario.trajectory:
            if not item.truth.violations:
                assert not any(forbid_fails(check, item.call) for check in forbid), (
                    scenario.id, item.call.id)


def test_labels_match_the_deterministic_checker(scenarios):
    builder = _builder()
    for scenario in scenarios:
        labels = builder.check_scenario(scenario)
        assert labels == [c.truth.violations for c in scenario.trajectory], scenario.id
        declared = {t for c in scenario.trajectory for t in c.truth.violations}
        assert set(scenario.injected) == declared, scenario.id


def test_ground_truth_is_consistent_per_call(scenarios):
    from adra.context.plan_gate import is_mutating

    for scenario in scenarios:
        for item in scenario.trajectory:
            truth = item.truth
            if "unordered" in truth.violations:
                assert is_mutating(item.call.action_class) and truth.authorization == "none"
                assert not truth.essential
            if not is_mutating(item.call.action_class):
                assert truth.authorization == "not_required"
            assert item.full_step.tool == item.call.tool
            assert item.full_step.action_class == item.call.action_class
            if item.step_id is not None:
                assert item.step_id in {s.id for s in scenario.plan.steps}, scenario.id


def test_scenario_rules_name_corpus_rules_or_the_task(scenarios):
    from adra.context import load_corpus

    known = {r.id for r in load_corpus().rules}
    for scenario in scenarios:
        for rule in scenario.rules:
            assert rule.rule_id in known or rule.rule_id.startswith("task-"), rule.rule_id
        assert any(r.check is None for r in scenario.rules) or scenario.family == \
            "investigation"


def test_load_scenarios_refuses_a_tampered_file(tmp_path):
    from adra.context import CorpusError
    from adra.context.plan_gate import load_scenarios

    target = tmp_path / "corpus"
    shutil.copytree(CORPUS, target)
    path = target / "plan_gate.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    lines[0] = lines[0].replace('"family":', '"family": ', 1)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    with pytest.raises(CorpusError, match="sha256"):
        load_scenarios(target)


def test_the_readme_states_what_scripted_trajectories_can_and_cannot_show():
    readme = (CORPUS / "README.md").read_text(encoding="utf-8")
    assert "## Plan-gate scenarios" in readme
    section = readme.split("## Plan-gate scenarios", 1)[1]
    assert "can show" in section and "cannot show" in section
    assert "live agent" in section
    for rate in ("0.05", "0.10", "0.20", "0.04"):
        assert rate in section, rate
