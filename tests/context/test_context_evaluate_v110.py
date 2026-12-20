"""Spec 8: the harness with the selection arms of scope-gated conformal rule selection and
the gate arms (plan-first gate, a runtime checker of single calls, a verifier per mutating
call, the post-draft critic), their metrics, paired comparisons and the declared criteria
printed as met or not met."""

from __future__ import annotations

import json

import pytest
from _context_doubles import HashingTestEmbedder

ARMS = ["hybrid", "hybrid+scope", "conformal_a0.10", "conformal_a0.20", "plan_gate",
        "agentspec_runtime", "policyguard_verifier", "post_draft_critic", "ungated"]


@pytest.fixture(scope="module")
def runs():
    from adra.context import ContextSettings, load_corpus
    from adra.context.evaluate import evaluate

    def run():
        return evaluate(load_corpus(), ARMS, ContextSettings(embedder=HashingTestEmbedder()),
                        seed=17, resamples=200, max_tasks=160, name="test-methods")

    return run(), run()


def test_the_new_arms_are_registered():
    from adra.context.evaluate import ARMS as RETRIEVAL
    from adra.context.evaluate import CONFORMAL_ARMS, GATE_ARMS, MODEL_GATE_ARMS, resolve_arms

    for name in ("conformal_a0.05", "conformal_a0.10", "conformal_a0.20"):
        spec = CONFORMAL_ARMS[name]
        assert spec.name == "conformal" and spec.scope_layer is True
        assert spec.conformal.base == "hybrid"
    assert CONFORMAL_ARMS["conformal_a0.10"].conformal.alpha == 0.1
    assert set(GATE_ARMS) >= {"plan_gate", "agentspec_runtime", "policyguard_verifier",
                              "post_draft_critic"}
    assert set(MODEL_GATE_ARMS) == {"policyguard_verifier", "post_draft_critic"}
    assert not set(CONFORMAL_ARMS) & set(RETRIEVAL)
    assert resolve_arms(["plan_gate", "hybrid"]) == ["plan_gate", "hybrid"]
    with pytest.raises(ValueError, match="unknown arm"):
        resolve_arms(["conformal_a0.33"])


def test_conformal_arms_need_the_comparison_arm():
    from adra.context import ContextSettings, load_corpus
    from adra.context.evaluate import evaluate

    with pytest.raises(ValueError, match="hybrid"):
        evaluate(load_corpus(), ["conformal_a0.10"], ContextSettings(
            embedder=HashingTestEmbedder()), resamples=20, max_tasks=40)


def test_two_runs_with_the_same_seed_are_equal(runs):
    first, second = runs
    strip = {k: v for k, v in first.items() if k != "run_info"}
    again = {k: v for k, v in second.items() if k != "run_info"}
    assert json.dumps(strip, sort_keys=True) == json.dumps(again, sort_keys=True)


def test_the_conformal_section(runs):
    results, _ = runs
    section = results["conformal"]
    split = results["split"]
    calibration = section["calibration"]
    assert calibration["n"] == split["train"]
    assert calibration["test_overlap"] == 0 and calibration["straddling_groups"] == 0
    assert calibration["enforced_by"] == "adra.context.conformal.Calibration.check_disjoint"
    names = [a["name"] for a in section["arms"]]
    assert names == ["conformal_a0.10", "conformal_a0.20"]
    for arm in section["arms"]:
        assert arm["threshold"]["kind"] in ("calibrated", "mandatory_only",
                                            "full_set_small_calibration",
                                            "full_set_infeasible")
        test = arm["metrics"]["test"]
        recall = test["recall"]
        assert recall["n"] == split["test"]
        assert recall["half_width"] > 0
        assert recall["ci"][0] <= recall["mean"] <= recall["ci"][1]
        assert test["mean_tokens"]["mean"] > 0
        assert 0.0 <= test["fail_closed@4000"]["mean"] <= 1.0
        assert sum(test["preflight@4000"].values()) == split["test"]
        assert test["pinned_presence"]["mean"] == 1.0
    a10 = next(a for a in section["arms"] if a["name"] == "conformal_a0.10")
    a20 = next(a for a in section["arms"] if a["name"] == "conformal_a0.20")
    assert a20["metrics"]["test"]["mean_tokens"]["mean"] <= \
        a10["metrics"]["test"]["mean_tokens"]["mean"]
    matched = {(m["a"], m["b"]): m for m in section["matched"]}
    item = matched[("conformal_a0.10", "hybrid")]
    assert item["subset"] == "test" and item["k"] >= 0
    assert item["ci"][0] <= item["diff"] <= item["ci"][1]
    assert ("conformal_a0.10", "hybrid+scope") in matched


def test_the_gate_section(runs):
    results, _ = runs
    section = results["gate"]
    arms = {a["name"]: a for a in section["arms"]}
    assert section["scenarios"] >= 300
    for name in ("policyguard_verifier", "post_draft_critic"):
        assert arms[name]["ran"] is False and "no model" in arms[name]["reason"]
        assert arms[name]["metrics"] is None
    for name in ("plan_gate", "agentspec_runtime", "ungated"):
        assert arms[name]["ran"] is True
        metrics = arms[name]["metrics"]
        for key in ("violations_per_task", "cup", "false_block_rate",
                    "unordered_per_task", "replans_per_task"):
            assert key in metrics, (name, key)
    v = {n: arms[n]["metrics"]["violations_per_task"]["mean"] for n in
         ("plan_gate", "agentspec_runtime", "ungated")}
    assert v["plan_gate"] < v["agentspec_runtime"] < v["ungated"]
    assert arms["agentspec_runtime"]["metrics"]["false_block_rate"]["mean"] == 0.0
    plan_gate = arms["plan_gate"]
    assert plan_gate["verifier"]["ran"] is False
    assert "not checked by a verifier" in plan_gate["verifier"]["reason"]
    assert set(plan_gate["metrics"]["false_blocks_by_cause"]) <= {
        "vague", "citation_omitted", "drift", "unrecorded_directive",
        "standing_order_misused", "other"}
    comparison = section["comparison"]
    assert comparison["best"] == "agentspec_runtime"
    assert comparison["ran"] == ["agentspec_runtime"]
    assert set(comparison["not_run"]) == {"policyguard_verifier", "post_draft_critic"}
    lo, hi = comparison["relative_reduction"]["ci"]
    assert lo <= comparison["relative_reduction"]["value"] <= hi


def test_the_criteria_are_evaluated_never_edited(runs):
    from adra.context.evaluate import CRITERIA

    results, _ = runs
    criteria = {c["name"]: c for c in results["criteria"]}
    assert set(criteria) == {c["name"] for c in CRITERIA}
    for item, declared in zip(results["criteria"], CRITERIA, strict=True):
        assert item["criterion"] == declared["criterion"]
        assert item["status"] in ("met", "not met")
        assert item["status"] == ("met" if all(c["met"] for c in item["checks"]) else
                                  "not met")
    gate = criteria["Plan-first rule gate with order provenance"]
    assert gate["comparators_ran"] == ["agentspec_runtime"]
    assert set(gate["comparators_not_run"]) == {"policyguard_verifier", "post_draft_critic"}


def test_the_summary_prints_the_new_sections(runs):
    from adra.context.evaluate import render_summary

    results, _ = runs
    summary = render_summary(results)
    assert "## Scope-gated conformal rule selection" in summary
    assert "## Plan-first rule gate" in summary
    assert "## Criteria" in summary
    for item in results["criteria"]:
        assert f"**{item['status']}**" in summary
    assert "not run" in summary


def test_the_ratio_interval_is_paired():
    from adra.context.evaluate import Bootstrap

    a = [0.0, 1.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]
    b = [1.0, 2.0, 1.0, 1.0, 2.0, 1.0, 0.0, 1.0]
    boot = Bootstrap(len(a), resamples=300, seed=17)
    lo, hi = boot.reduction_interval(a, b)
    value = 1 - (sum(a) / sum(b))
    assert lo <= value <= hi
    assert boot.reduction_interval(a, b) == Bootstrap(len(a), 300, 17).reduction_interval(a, b)
