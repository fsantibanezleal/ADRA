"""I-23: three skeleton skills (data_validation, production_health, cost_review), registered
through the skill registry. Each has a typed intake, grounds through registry tools that
read from the DataProvider, attacks a rubric subset, and renders a report. With no pack
each runs on the emulator with generic example data; each has one example playbook."""

from __future__ import annotations

import pytest
from _helpers import PACK_EXAMPLES_DIR, events_of, make_settings

SKELETONS = ("data_validation", "production_health", "cost_review")
PACK = PACK_EXAMPLES_DIR / "example-review-pack"


def test_skeletons_are_registered_without_changing_the_built_in_six() -> None:
    from adra.skills import SKILLS, registered

    assert set(SKILLS) == {"code_review", "pr_eval", "experiment", "improve", "document",
                           "decide"}
    names = registered()
    for name in SKELETONS:
        assert names[name] == "built-in skeleton"


@pytest.mark.parametrize("name", SKELETONS)
def test_each_skeleton_runs_on_the_emulator_with_example_data(tmp_path, name) -> None:
    from adra.connectors.emulator import EmulatorData
    from adra.run import run_skill

    result = run_skill(name, settings=make_settings(tmp_path, data_provider=EmulatorData()))
    assert result.status in ("accepted", "escalated"), result.error
    tools = events_of(result, "tool.result")
    assert tools and all(t.payload.data.get("provider") == "emulator" for t in tools)
    report = result.artifacts[f"{name}.md"]
    assert report.startswith("# ") and "## Findings" in report
    # the generic example intake was used (run.started records the caller's empty intake)
    plan = [ev.payload for ev in events_of(result, "node.finished") if ev.payload.node == "plan"]
    assert plan[0].detail["intake"] == "example"


def test_data_validation_flags_failed_checks_with_the_rubric_item(tmp_path) -> None:
    from adra.connectors.emulator import EmulatorData
    from adra.run import run_skill

    result = run_skill("data_validation", {"table": "payments_settlement", "checks": [
        {"kind": "not_null", "column": "status"},
        {"kind": "unique", "column": "id"},
        {"kind": "range", "column": "amount", "min": 10, "max": 1000}]},
        settings=make_settings(tmp_path, data_provider=EmulatorData()))
    findings = [f for t in events_of(result, "tool.result") for f in t.payload.findings]
    failed = [f for f in findings if f.rubric_id == "data_check_failed"]
    assert len(failed) == 1 and "amount" in failed[0].message
    assert result.status == "escalated"


def test_a_typed_intake_refuses_a_bad_value(tmp_path) -> None:
    from adra.connectors.emulator import EmulatorData
    from adra.run import run_skill

    result = run_skill("cost_review", {"threshold": "lots"},
                       settings=make_settings(tmp_path, data_provider=EmulatorData()))
    assert result.status == "failed" and result.error.node == "plan"
    assert "threshold" in result.error.message


def test_an_identifier_that_is_not_a_plain_name_is_refused(tmp_path) -> None:
    from adra.connectors.emulator import EmulatorData
    from adra.run import run_skill

    result = run_skill("data_validation", {"table": "t; DROP TABLE x", "checks": []},
                       settings=make_settings(tmp_path, data_provider=EmulatorData()))
    assert result.status == "failed" and "identifier" in result.error.message


@pytest.mark.parametrize("name", SKELETONS)
def test_without_a_data_provider_a_skeleton_stops_before_grounding(tmp_path, name) -> None:
    from adra.run import run_skill

    result = run_skill(name, settings=make_settings(tmp_path))
    assert result.status == "failed" and result.error.error_type == "DataProviderMissing"
    assert result.error.node == "plan"


@pytest.mark.parametrize(("playbook", "skeleton"), [
    ("example_data_validation", "data_validation"),
    ("example_production_health", "production_health"),
    ("example_cost_review", "cost_review")])
def test_each_skeleton_has_an_example_playbook_that_runs(tmp_path, playbook, skeleton) -> None:
    from adra.connectors.emulator import EmulatorData
    from adra.run import run_skill

    settings = make_settings(tmp_path, rules_packs=[PACK], data_provider=EmulatorData())
    assert playbook in [spec.name for spec, _ in settings.rules.playbooks]
    result = run_skill(playbook, settings=settings)
    assert result.status in ("accepted", "escalated"), result.error
    tools = events_of(result, "tool.result")
    assert tools and all(t.payload.data.get("provider") == "emulator" for t in tools)


def test_production_health_and_cost_review_find_the_seeded_problems(tmp_path) -> None:
    from adra.connectors.emulator import EmulatorData
    from adra.run import run_skill

    settings = make_settings(tmp_path, data_provider=EmulatorData())
    health = run_skill("production_health", settings=settings)
    ids = {f.rubric_id for t in events_of(health, "tool.result") for f in t.payload.findings}
    assert "job_run_failures" in ids
    cost = run_skill("cost_review", settings=settings)
    ids = {f.rubric_id for t in events_of(cost, "tool.result") for f in t.payload.findings}
    assert "cost_threshold_exceeded" in ids
