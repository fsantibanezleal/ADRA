"""I-21: experiments ground through a DataProvider. The model proposes probe specs from the
question and the schema; probes run only through DataProvider.run_sql; a failed probe is
recorded with its reason, never as zero rows; hypotheses are written after the probes;
without a DataProvider the run stops before grounding with an error naming it."""

from __future__ import annotations

import json

import pytest
from _helpers import ScriptedModel, events_of, make_settings


def _intake(**extra):
    return {"slug": "settlement-check", "question": "Are failed settlements rare?", **extra}


def test_run_probe_success_and_failure_shapes() -> None:
    from adra.connectors.emulator import EmulatorData
    from adra.tools.probe_tools import ProbeSpec, run_probe

    data = EmulatorData()
    ok = run_probe(data, ProbeSpec(id="p01", sql="SELECT status, COUNT(*) AS n FROM "
                                              "payments_settlement GROUP BY status"))
    assert ok.ran and ok.tool == "data_probe"
    assert ok.data["columns"] == ["status", "n"] and ok.data["row_count"] == 2
    bad = run_probe(data, ProbeSpec(id="p02", sql="SELECT * FROM no_such_table"))
    assert not bad.ran and bad.reason.startswith("error:") and "no_such_table" in bad.reason
    assert "rows" not in bad.data and "row_count" not in bad.data
    assert bad.data["failure"]["kind"] == "error"


def test_a_write_statement_is_refused_and_never_reaches_the_provider() -> None:
    from adra.tools.probe_tools import ProbeSpec, run_probe

    class Recorder:
        name = "recorder"

        def __init__(self) -> None:
            self.calls: list[str] = []

        def run_sql(self, sql):
            self.calls.append(sql)
            return {"columns": [], "rows": []}

    rec = Recorder()
    for sql in ("DROP TABLE payments_settlement", "SELECT 1; DELETE FROM t",
                "UPDATE t SET a = 1", "INSERT INTO t VALUES (1)"):
        res = run_probe(rec, ProbeSpec(id="w", sql=sql))
        assert not res.ran and res.data["failure"]["kind"] == "refused", sql
    assert rec.calls == []


@pytest.mark.parametrize(("message", "kind"), [
    ("PERMISSION_DENIED: User does not have SELECT on table", "permission"),
    ("Insufficient privileges", "permission"),
    ("statement timed out after 30s", "timeout"),
])
def test_failure_kinds_are_classified(message, kind) -> None:
    from adra.tools.probe_tools import ProbeSpec, run_probe

    class Failing:
        name = "failing"

        def run_sql(self, sql):
            raise RuntimeError(message)

    res = run_probe(Failing(), ProbeSpec(id="f", sql="SELECT 1"))
    assert res.data["failure"]["kind"] == kind and res.reason.startswith(f"{kind}:")


def test_without_a_data_provider_the_run_stops_before_grounding(tmp_path) -> None:
    from adra.run import run_skill

    result = run_skill("experiment", _intake(probes=[{"id": "p01", "sql": "SELECT 1"}]),
                       settings=make_settings(tmp_path))
    assert result.status == "failed"
    assert result.error.error_type == "DataProviderMissing" and result.error.node == "plan"
    assert "data_provider" in result.error.message
    assert not events_of(result, "tool.result")
    started = [ev.payload.node for ev in events_of(result, "node.started")]
    assert "ground" not in started


def test_fixture_only_probes_replay_without_a_provider(tmp_path) -> None:
    from adra.run import run_skill

    result = run_skill("experiment", {"slug": "exp", "probes": [
        {"sql": "SELECT 1", "fixture": {"rows": [["1"]]}}]}, settings=make_settings(tmp_path))
    assert result.status == "accepted"
    probe = events_of(result, "tool.result")[0].payload
    assert probe.tool == "data_probe" and probe.data["provider"] == "replay"


def test_probes_run_through_the_provider_with_one_failure_recorded(tmp_path) -> None:
    from adra.connectors.emulator import EmulatorData
    from adra.run import run_skill

    model = ScriptedModel({"probe_plan": [json.dumps({"probes": [
        {"id": "m01", "sql": "SELECT COUNT(*) AS n FROM payments_settlement WHERE "
                             "status = 'failed'", "purpose": "count failed settlements"}]})]})
    result = run_skill("experiment", _intake(probes=[
        {"id": "p01", "sql": "SELECT * FROM missing_ledger", "purpose": "ledger rows"}]),
        settings=make_settings(tmp_path, data_provider=EmulatorData()), model=model)
    assert result.status in ("accepted", "escalated"), result.error
    tools = {ev.payload.name: ev.payload for ev in events_of(result, "tool.result")}
    assert set(tools) == {"probe_p01", "probe_m01"}
    # the record keeps nested values within its limits; the count and the CSV asset carry it
    assert tools["probe_m01"].ran and tools["probe_m01"].data["row_count"] == 1
    page_set = events_of(result, "run.decided")[0].payload.page_set
    assert [a.content for a in page_set.assets] == ["n\n1\n"]
    failed = tools["probe_p01"]
    assert not failed.ran and "missing_ledger" in failed.reason and "rows" not in failed.data
    # the planner saw the schema; hypotheses were written after the probes
    plan_call = next(c for c in model.calls if c[0] == "probe_plan")
    assert "payments_settlement" in plan_call[2] and "Are failed settlements rare?" in plan_call[2]
    order = [c[0] for c in model.calls]
    assert order.index("probe_plan") < order.index("experiment")
    seqs = {ev.type: ev.seq for ev in events_of(result, "tool.result")}
    generate_call = next(ev for ev in events_of(result, "model.call")
                     if ev.payload.node == "experiment")
    assert generate_call.seq > seqs["tool.result"]
    experiment_user = next(c for c in model.calls if c[0] == "experiment")[2]
    assert "missing_ledger" in experiment_user and "FAILED" in experiment_user


def test_the_report_and_page_set_show_a_failed_probe_with_its_reason(tmp_path) -> None:
    from adra.connectors.emulator import EmulatorData
    from adra.run import run_skill

    result = run_skill("experiment", _intake(probes=[
        {"id": "p01", "sql": "SELECT status FROM payments_settlement"},
        {"id": "p02", "sql": "SELECT * FROM missing_ledger"}]),
        settings=make_settings(tmp_path, data_provider=EmulatorData()))
    page_set = events_of(result, "run.decided")[0].payload.page_set
    assert page_set.root.endswith("-settlement-check")
    version = page_set.versions[0]
    assert version.path == f"{page_set.root}/v01.md"
    assert "p02" in version.content and "FAILED" in version.content
    assert "missing_ledger" in version.content
    assert "0 rows" not in version.content
    assert page_set.synthesis is not None
    assert [a.name for a in page_set.assets] == [f"{page_set.root}-v01-p01.csv"]
    assert set(result.artifacts) == {page_set.parent.path, version.path,
                                     page_set.synthesis.path}


def test_a_permission_failure_cannot_be_concluded_as_no_access_without_preflight(tmp_path) -> None:
    from adra.run import run_skill

    class Denied:
        name = "denied"

        def run_sql(self, sql):
            raise RuntimeError("PERMISSION_DENIED: no SELECT on the table")

        def describe(self):
            return {"t": ["a"]}

    result = run_skill("experiment", _intake(probes=[{"id": "p01", "sql": "SELECT a FROM t"}]),
                       settings=make_settings(tmp_path, data_provider=Denied()))
    blocking = {f.rubric_id for ev in events_of(result, "critic.verdict")
                for f in ev.payload.blocking}
    assert "unverifiable_no_access" in blocking


def test_sql_tools_is_a_data_provider_with_a_deprecated_probe_wrapper() -> None:
    from adra.connectors.base import DataProvider
    from adra.tools import sql_tools

    cli = sql_tools.DatabricksCliData(profile="example", warehouse_id="w1")
    assert isinstance(cli, DataProvider) and cli.name == "databricks_cli"
    with pytest.raises(PermissionError):
        cli.run_sql("SELECT 1")   # allow_external is off: no CLI is started
    with pytest.warns(DeprecationWarning):
        res = sql_tools.sql_probe("SELECT 1", fixture={"rows": [["1"]]})
    assert res.ran and res.data["rows"] == [["1"]]
