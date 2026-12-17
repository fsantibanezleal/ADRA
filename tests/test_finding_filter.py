"""I-11: the finding filter (after the critic, before the decision)."""

from __future__ import annotations

from _helpers import PACK_EXAMPLES_DIR, events_of, make_settings, write_pack

from adra.filters import apply_filters
from adra.rules_pack import load_packs
from adra.run import PullRequestSource, run_skill
from adra.state import Finding, Severity

CI_OK = {"stdout": "Ran 3 tests in 0.1s\nOK", "returncode": 0}


def _det(rubric_id: str, severity=Severity.BLOCKER, location="src/app.py:3") -> Finding:
    return Finding(severity=severity, category="destructive", message=f"{rubric_id} finding",
                   location=location, source="deletion_scan", rubric_id=rubric_id)


def _semantic(rubric_id="contract_drift", location="telemetry/models/route.py:2") -> Finding:
    return Finding(severity=Severity.MAJOR, category="contract", message="schema widened",
                   location=location, source="critic-llm", rubric_id=rubric_id)


def _rules(tmp_path, text: str, name="filter_pack"):
    return load_packs([write_pack(tmp_path, name, {"filters.yaml": text})])


def test_a_pack_rule_drops_with_its_reason_and_the_record_keeps_it(tmp_path):
    rules = _rules(tmp_path, """\
rules:
  - id: generated_paths
    match: {rubric_ids: [contract_drift], paths: ["telemetry/**"]}
    action: drop
    reason: Generated models are reviewed upstream.
""")
    result = apply_filters([_semantic()], intake={}, rules=rules, deterministic_ids=set())
    assert result.kept == []
    [entry] = result.filtered
    assert entry.action == "drop" and entry.reason == "Generated models are reviewed upstream."
    assert entry.origin == "filter_pack:filters.yaml#generated_paths"
    assert entry.finding.rubric_id == "contract_drift"


def test_a_pack_rule_downgrades_and_the_finding_stays_visible(tmp_path):
    rules = _rules(tmp_path, """\
rules:
  - id: soften
    match: {text: "schema widened"}
    action: downgrade
    to: minor
    reason: Additive columns are announced in the changelog.
""")
    result = apply_filters([_semantic()], intake={}, rules=rules, deterministic_ids=set())
    [kept] = result.kept
    assert kept.severity is Severity.MINOR and not kept.is_blocking
    [entry] = result.filtered
    assert (entry.action, entry.original_severity, entry.new_severity) == (
        "downgrade", "major", "minor")


def test_an_intent_declaration_never_silences_a_deterministic_blocker(tmp_path):
    intake = {"intended_change": {"intent": "Retire the old notebook.", "intended": [
        {"rubric_id": "destructive_deletions", "path": "src/**",
         "reason": "the old module is retired"}]}}
    blocker = _det("destructive_deletions")
    result = apply_filters([blocker], intake=intake, rules=load_packs([]),
                           deterministic_ids={"destructive_deletions"})
    assert result.kept == [blocker]
    [entry] = result.filtered
    assert entry.action == "refused" and "intent" in entry.reason


def test_an_intent_declaration_downgrades_a_semantic_finding_and_says_why():
    intake = {"intended_change": {"intended": [
        {"rubric_id": "contract_drift", "path": "telemetry/**",
         "reason": "the widened schema is the purpose of this change"}]}}
    result = apply_filters([_semantic()], intake=intake, rules=load_packs([]),
                           deterministic_ids=set())
    [kept] = result.kept
    assert kept.severity is Severity.MINOR
    assert result.filtered[0].origin == "intake:intended_change"
    assert "purpose of this change" in result.filtered[0].reason


def test_only_a_pack_rule_naming_the_id_drops_a_deterministic_blocker(tmp_path):
    by_path = _rules(tmp_path, """\
rules:
  - id: path_only
    match: {paths: ["src/**"]}
    action: drop
    reason: Path-wide silence.
""", name="by_path")
    result = apply_filters([_det("destructive_deletions")], intake={}, rules=by_path,
                           deterministic_ids={"destructive_deletions"})
    assert len(result.kept) == 1 and result.filtered[0].action == "refused"
    named = _rules(tmp_path, """\
rules:
  - id: named
    match: {rubric_ids: [destructive_deletions], paths: ["src/**"]}
    action: drop
    reason: The src tree is regenerated on every build.
""", name="named")
    result = apply_filters([_det("destructive_deletions")], intake={}, rules=named,
                           deterministic_ids={"destructive_deletions"})
    assert result.kept == [] and result.filtered[0].action == "drop"


def test_a_disabled_item_is_filtered_with_the_pack_that_disabled_it(tmp_path):
    rules = load_packs([write_pack(tmp_path, "disabler", {
        "rubric/off.yaml": "items:\n  - id: contract_drift\n    disabled: true\n"})])
    result = apply_filters([_semantic()], intake={}, rules=rules, deterministic_ids=set())
    assert result.kept == []
    assert result.filtered[0].action == "drop"
    assert result.filtered[0].origin == "disabler:rubric/off.yaml"


def test_the_post_filter_verdict_drives_the_decision(tmp_path):
    pack = write_pack(tmp_path, "pytest_repo", {"filters.yaml": """\
rules:
  - id: pytest_discovery
    match: {rubric_ids: [test_discoverability], paths: ["pkg/**"]}
    action: drop
    reason: This repository's CI runs pytest, which collects *_test.py files.
"""})
    intake = {"diff": "+++ b/pkg/checks_test.py\n@@ -0,0 +1,1 @@\n+x = 1\n",
              "ci_command": "python -m pytest", "ci_fixture": CI_OK}
    result = run_skill("code_review", intake, settings=make_settings(tmp_path, rules_packs=[pack]))
    assert result.status == "accepted"
    verdict = events_of(result, "critic.verdict")[-1].payload
    assert verdict.clean and [f.finding.rubric_id for f in verdict.filtered] == [
        "test_discoverability"]
    assert "Filtered findings" in result.artifacts["review.md"]


def test_the_example_pack_filters_on_emulator_pr_101_and_the_leak_still_blocks(tmp_path):
    pack = PACK_EXAMPLES_DIR / "example-review-pack"
    result = run_skill("code_review", settings=make_settings(tmp_path, rules_packs=[pack]),
                       source=PullRequestSource(number=101, binding={"provider": "emulator"}))
    assert result.status == "escalated"
    verdict = events_of(result, "critic.verdict")[-1].payload
    assert [f.finding.rubric_id for f in verdict.filtered if f.action == "downgrade"] == [
        "test_discoverability"]
    assert "language_leak" in {f.rubric_id for f in verdict.blocking}
    assert "test_discoverability" in {f.rubric_id for f in verdict.advisories}
