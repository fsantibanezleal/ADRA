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
    with pytest.warns(DeprecationWarning):
        refused = sql_tools.sql_probe("DROP TABLE t", fixture={"rows": [["1"]]})
    assert not refused.ran and "rows" not in refused.data


# --- issue 54: the probe refusal is the connectors' read guard, SQL and KQL -------------


def test_the_probe_refusal_is_the_connector_read_guard() -> None:
    from adra.connectors.readonly import check_kql, check_sql
    from adra.tools.probe_tools import refusal

    for sql in ("SELECT 1", "DROP TABLE t", "WITH x AS (SELECT 1) INSERT INTO t SELECT 1",
                "SELECT 'DROP TABLE t' AS s", "/* c */ DELETE FROM t", "SELECT updated_at FROM t"):
        assert refusal(sql) == check_sql(sql)
        assert refusal(sql, "sql") == check_sql(sql)
    for kql in ("AppTraces | take 1", ".drop table T", "T | evaluate python(typeof(*), 'x')",
                'AppTraces | where Message has ".drop"'):
        assert refusal(kql, "kql") == check_kql(kql)
    with pytest.raises(ValueError):
        refusal("SELECT 1", "cypher")


@pytest.mark.parametrize("sql", [
    "", "   ", "SELECT 1; DELETE FROM t", "DROP TABLE payments_settlement",
    "UPDATE t SET a = 1", "INSERT INTO t VALUES (1)", "MERGE INTO t USING s ON 1 = 1",
    "CREATE TABLE t (a INT)", "ALTER TABLE t ADD COLUMN b INT", "TRUNCATE TABLE t",
    "GRANT SELECT ON t TO u", "REVOKE SELECT ON t FROM u", "SELECT replace(a, 'x', 'y') FROM t",
    "PRAGMA writable_schema = 1", "SELECT * FROM t WHERE attach = 1", "EXEC sp_who",
    "SELECT 1 EXECUTE", "COPY INTO t FROM 'x'", "CALL p()", "SELECT * FROM t DETACH",
    "CREATE OR REPLACE VIEW v AS SELECT 1", "not sql at all",
])
def test_the_former_probe_refusals_still_hold(sql: str) -> None:
    from adra.tools.probe_tools import refusal

    assert refusal(sql) is not None


class _KqlRecorder:
    """A KQL data provider (an Azure Monitor stand-in) that records what it is sent."""

    def __init__(self, name: str = "azure", dialect: str | None = "kql") -> None:
        self.name = name
        if dialect is not None:
            self.dialect = dialect
        self.calls: list[str] = []

    def run_sql(self, kql):
        self.calls.append(kql)
        return {"columns": ["n"], "rows": [[3]]}


@pytest.mark.parametrize("declared", ["kql", None], ids=["declared dialect", "by name"])
def test_an_azure_binding_runs_a_read_kql_probe(declared) -> None:
    from adra.tools.probe_tools import ProbeSpec, run_probe

    azure = _KqlRecorder(dialect=declared)
    read = "AppTraces | where SeverityLevel >= 3 | summarize n = count()"
    ok = run_probe(azure, ProbeSpec(id="k01", sql=read))
    assert ok.ran and ok.data["rows"] == [[3]] and ok.data["row_count"] == 1
    for bad in (".drop table AppTraces", "// c\n.set-or-append T <| print 1",
                "AppTraces | take 1; .drop table T", "AppTraces | evaluate r(typeof(*), 'x')"):
        res = run_probe(azure, ProbeSpec(id="k02", sql=bad))
        assert not res.ran and res.data["failure"]["kind"] == "refused", bad
    assert azure.calls == [read]


def test_a_sql_provider_still_refuses_a_kql_pipe_chain() -> None:
    from adra.connectors.emulator import EmulatorData
    from adra.tools.probe_tools import ProbeSpec, run_probe

    res = run_probe(EmulatorData(), ProbeSpec(id="k01", sql="payments_settlement | take 1"))
    assert not res.ran and res.data["failure"]["kind"] == "refused"


@pytest.fixture
def fake_azure_monitor(monkeypatch):
    """A stand-in ``azure-monitor-query`` that records the KQL it is sent."""
    import sys
    import types

    sent: list[str] = []

    class LogsQueryStatus:
        SUCCESS = "Success"
        FAILURE = "Failure"

    class LogsQueryClient:
        def __init__(self, credential):
            self.credential = credential

        def query_workspace(self, workspace_id, query, timespan):
            sent.append(query)
            return types.SimpleNamespace(status=LogsQueryStatus.SUCCESS, tables=[
                types.SimpleNamespace(columns=["n"], rows=[[42]])])

    azure = types.ModuleType("azure")
    monitor = types.ModuleType("azure.monitor")
    query = types.ModuleType("azure.monitor.query")
    query.LogsQueryClient, query.LogsQueryStatus = LogsQueryClient, LogsQueryStatus
    azure.monitor, monitor.query = monitor, query
    for name, module in (("azure", azure), ("azure.monitor", monitor),
                         ("azure.monitor.query", query)):
        monkeypatch.setitem(sys.modules, name, module)
    return sent


def test_an_experiment_on_an_azure_monitor_connector_runs_its_kql_probes(
        fake_azure_monitor, tmp_path) -> None:
    import types

    from adra.connectors.azure import AzureMonitorData
    from adra.run import run_skill

    class Token:
        def get_token(self, *scopes, **kwargs):
            return types.SimpleNamespace(token="t", expires_on=0)

    azure = AzureMonitorData("ws-1", credential=Token(), allow_external=True)
    result = run_skill("experiment", _intake(probes=[
        {"id": "k01", "sql": "AppTraces | where SeverityLevel >= 3 | count"},
        {"id": "k02", "sql": ".drop table AppTraces"}]),
        settings=make_settings(tmp_path, data_provider=azure))
    tools = {ev.payload.name: ev.payload for ev in events_of(result, "tool.result")}
    assert tools["probe_k01"].ran and tools["probe_k01"].data["row_count"] == 1
    page_set = events_of(result, "run.decided")[0].payload.page_set
    assert [a.content for a in page_set.assets] == ["n\n42\n"]  # the KQL rows, as CSV
    assert not tools["probe_k02"].ran
    assert tools["probe_k02"].data["failure"]["kind"] == "refused"
    assert fake_azure_monitor == ["AppTraces | where SeverityLevel >= 3 | count"]


def test_a_closed_connector_is_a_refusal_not_a_missing_grant(tmp_path) -> None:
    """``allow_external`` false is a local refusal: no access preflight, no
    ``unverifiable_no_access`` finding."""
    from adra.tools import sql_tools
    from adra.tools.probe_tools import ProbeSpec, run_probe

    res = run_probe(sql_tools.DatabricksCliData("example", "w1"),
                    ProbeSpec(id="p01", sql="SELECT 1"))
    assert not res.ran and res.data["failure"]["kind"] == "refused"
    assert "allow_external" in res.reason
    assert not res.findings and "preflight" not in res.data
