"""I-24: rubric additions. Engineering and model items, each with an id, severity, kind,
applies_to and impact. Deterministic items have a grounding check that fires on a synthetic
diff and stays silent on a clean one; semantic items reach the critic prompt and map to
their severity when the model raises them. Existing ids are unchanged."""

from __future__ import annotations

import json

import pytest
from _helpers import ScriptedModel

from adra import critic as critic_mod
from adra import rubric
from adra.config import Settings
from adra.state import RunState, ToolResult

EXISTING_IDS = {
    "stale_merge_base", "destructive_deletions", "dropped_bundle_resource", "bundle_validate",
    "exact_ci_repro", "zero_tests_no_data", "test_discoverability", "unverified_claim",
    "unverifiable_no_access", "conclusion_beyond_evidence", "convention_conformance",
    "contract_drift", "swallowed_error", "minimum_functional", "blast_radius", "language_leak",
    "overclaim_language", "fixed_by_deletion", "over_deletion_regression",
    "feature_self_activates", "validated_config_mismatch", "premise_vs_prod",
    "aggressive_threshold_no_fallback", "driver_collect_oom", "temporary_exception_not_fix",
    "warm_cache_not_evidence", "conflicting_reference_values"}

# id -> (synthetic diff that must fire, clean diff that must not, extra scan arguments)
DETERMINISTIC = {
    "schema_change_by_alter": (
        "+++ b/sql/orders.sql\n+ALTER TABLE orders ADD COLUMN eta INT\n",
        "+++ b/jobs/orders.py\n+df.write.option('mergeSchema', 'true').saveAsTable(t)\n", {}),
    "timezone_naive_datetime": (
        "+++ b/jobs/window.py\n+start = datetime.now()\n+end = datetime.utcnow()\n",
        "+++ b/jobs/window.py\n+start = datetime.now(timezone.utc)\n", {}),
    "schedule_change": (
        "+++ b/resources/job.yml\n+      quartz_cron_expression: '0 0/15 * * * ?'\n",
        "+++ b/resources/job.yml\n+      max_concurrent_runs: 1\n", {}),
    "personal_notification_recipient": (
        ("+++ b/resources/job.yml\n+      email_notifications:\n+        on_failure:\n"
        "+          - first.last@example.com\n"),
        ("+++ b/resources/job.yml\n+      email_notifications:\n+        on_failure:\n"
        "+          - ${var.alert_group}\n"), {}),
    "ignored_path_committed": (
        "+++ b/.env\n+TOKEN_NAME=value\n+++ b/pkg/__pycache__/mod.cpython-313.pyc\n+x\n",
        "+++ b/pkg/mod.py\n+x = 1\n", {}),
    "ci_time_margin": (
        "+++ b/pkg/mod.py\n+x = 1\n",
        "+++ b/pkg/mod.py\n+x = 1\n", {"fire": {"ci_duration_s": 330, "ci_timeout_s": 360},
                                       "clean": {"ci_duration_s": 180, "ci_timeout_s": 360}}),
    "temporal_split": (
        "+++ b/model/train.py\n+X_tr, X_te = train_test_split(X, test_size=0.2)\n",
        "+++ b/model/train.py\n+X_tr, X_te = train_test_split(X, test_size=0.2, shuffle=False)\n",
        {}),
    "reproducibility_seed": (
        "+++ b/model/train.py\n+clf = RandomForestClassifier(n_estimators=200)\n",
        ("+++ b/model/train.py\n+clf = RandomForestClassifier(n_estimators=200, "
        "random_state=7)\n"), {}),
}

SEMANTIC = ("job_dependency_order", "idempotent_write_key", "source_read_grant",
            "model_leakage", "champion_gate", "drift_monitoring")


def test_existing_ids_are_unchanged_and_new_items_are_complete() -> None:
    ids = {it.id for it in rubric.RUBRIC}
    assert EXISTING_IDS <= ids
    for rid in (*DETERMINISTIC, *SEMANTIC):
        item = rubric.get(rid)
        assert item.impact and item.method and item.incident and item.applies_to
        assert item.kind == ("deterministic" if rid in DETERMINISTIC else "semantic")
        assert rid in rubric.DETERMINISTIC_IDS or item.kind == "semantic"
    assert rubric.get("model_leakage").severity.value == "blocker"


@pytest.mark.parametrize("rid", sorted(DETERMINISTIC))
def test_each_deterministic_item_fires_on_a_synthetic_diff_and_not_on_a_clean_one(rid) -> None:
    from adra.tools.engineering_tools import engineering_scan

    fire, clean, extra = DETERMINISTIC[rid]
    hit = engineering_scan(fire, **extra.get("fire", {}))
    assert rid in {f.rubric_id for f in hit.findings}, hit.findings
    finding = next(f for f in hit.findings if f.rubric_id == rid)
    assert finding.severity == rubric.get(rid).severity and finding.impact
    if rid != "ci_time_margin":
        assert finding.location.split(":")[0] in fire
    quiet = engineering_scan(clean, **extra.get("clean", {}))
    assert rid not in {f.rubric_id for f in quiet.findings}, quiet.findings


@pytest.mark.parametrize("rid", SEMANTIC)
def test_each_semantic_item_reaches_the_critic_and_maps_to_its_severity(rid) -> None:
    item = rubric.get(rid)
    skill = item.applies_to[0]
    assert f"`{rid}`" in rubric.prompt_block(skill)
    # the CI command ran, so the exact-CI rule of code_review stays quiet in this state
    state = RunState(skill=skill, intake={"diff": "+++ b/jobs/a.py\n+x = 1\n",
                                          "ci_command": "pytest -q"},
                     draft="a benign english draft",
                     grounding={"ci_command": ToolResult(tool="ci_command")})
    reply = json.dumps({"clean": False, "blocking": [
        {"rubric_id": rid, "message": "synthetic violation", "location": "jobs/a.py:1"}]})
    verdict = critic_mod.criticize(ScriptedModel({"critic": [reply]}), state, Settings())
    raised = [*verdict.blocking, *verdict.advisories]
    assert [(f.rubric_id, f.severity) for f in raised] == [(rid, item.severity)]
    clean = critic_mod.criticize(ScriptedModel({"critic": [json.dumps(
        {"clean": True, "blocking": []})]}), state, Settings())
    assert rid not in {f.rubric_id for f in [*clean.blocking, *clean.advisories]}


def test_review_skills_ground_on_the_engineering_scan(tmp_path) -> None:
    from _helpers import events_of, make_settings

    from adra.run import run_skill

    diff = "+++ b/jobs/window.py\n+start = datetime.now()\n"
    result = run_skill("code_review", {"diff": diff}, settings=make_settings(tmp_path))
    tools = {ev.payload.name: ev.payload for ev in events_of(result, "tool.result")}
    assert "timezone_naive_datetime" in {f.rubric_id for f in tools["engineering_scan"].findings}


def test_the_engineering_scan_is_a_registry_tool_for_playbooks() -> None:
    from adra.tools.registry import TOOLS

    assert "engineering_scan" in TOOLS
    res = TOOLS["engineering_scan"].call(
        {"diff": "+++ b/a.sql\n+ALTER TABLE t ADD COLUMN c INT\n"}, None)
    assert "schema_change_by_alter" in {f.rubric_id for f in res.findings}
