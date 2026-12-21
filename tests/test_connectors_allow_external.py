"""Issue 54: one meaning of ``allow_external`` for every data connector, and ``allow_write``.

- ``allow_external`` false: the connector sends no query. Construction, ``health()`` and
  ``run_sql`` build no client, look up no credential, read no environment variable, start
  no process and open no socket; the refusal names the setting. Proven here with
  tripwires that raise on each of those side effects.
- The read guard runs first, before ``allow_external`` and before any client: a write is
  refused the same way with the setting true or false.
- The emulator never leaves the machine (it ignores ``allow_external``) and still applies
  the read guard.
- ``allow_write`` is false by default and only a caller in code sets it: never a binding, a
  tool, the experiment skill or an environment variable.
"""

from __future__ import annotations

import ast
import inspect
import json
import os
import socket
import sqlite3
import subprocess
import sys
import types
from collections.abc import Iterator, MutableMapping
from contextlib import contextmanager
from pathlib import Path

import pytest
from _helpers import ScriptedModel, events_of, make_settings

from adra.connectors.readonly import ExternalCallsDisabled, ReadOnlyViolation

REPO = Path(__file__).resolve().parent.parent
PACKAGE = REPO / "adra"

WRITES = ["DELETE FROM t", "DROP TABLE t", "WITH x AS (SELECT 1) INSERT INTO t SELECT 1",
          "SELECT 1; DROP TABLE t", "-- c\nUPDATE t SET a = 1", "SELECT a INTO t2 FROM t",
          "OPTIMIZE t", "VACUUM t", "MERGE INTO t USING s ON 1 = 1 WHEN MATCHED THEN DELETE"]
KQL_WRITES = [".drop table T", "// c\n.set-or-append T <| print 1", "print 1; .drop table T",
              "T | evaluate python(typeof(*), 'x')"]


# --- tripwires ---------------------------------------------------------------------------


class Tripped(AssertionError):
    """A side effect that ``allow_external=False`` forbids was attempted."""


def _trip(what: str):
    def fn(*args, **kwargs):
        raise Tripped(f"tripwire: {what}")
    return fn


def _trip_class(what: str) -> type:
    class Trip:
        def __init__(self, *args, **kwargs) -> None:
            raise Tripped(f"tripwire: {what}")
    return Trip


class TripEnviron(MutableMapping):
    """``os.environ`` whose every read raises: a credential or setting lookup."""

    def _trip(self, *args, **kwargs):
        raise Tripped("tripwire: environment read")

    __getitem__ = __setitem__ = __delitem__ = __iter__ = __len__ = __contains__ = _trip
    get = copy = keys = items = values = _trip


class TripSource:
    """A credential source whose lookup raises."""

    name = "trip"

    def resolve(self):
        raise Tripped("tripwire: credential lookup")

    def status(self):
        raise Tripped("tripwire: credential status")


class TripCredential:
    """An Azure credential whose token lookup raises."""

    def get_token(self, *scopes, **kwargs):
        raise Tripped("tripwire: token lookup")


def _trip_module(name: str) -> types.ModuleType:
    """A stand-in client library: importing any name from it raises."""
    module = types.ModuleType(name)

    def __getattr__(attr: str):
        if attr.startswith("__"):
            raise AttributeError(attr)
        raise Tripped(f"tripwire: client library {name}.{attr} used")

    module.__getattr__ = __getattr__
    return module


@contextmanager
def nothing_leaves_the_machine(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Every client library, credential, environment read, process start, socket and HTTP
    call raises inside the block."""
    with monkeypatch.context() as m:
        for name in ("databricks", "databricks.sdk", "databricks.sdk.service",
                     "databricks.sdk.service.sql", "azure", "azure.identity", "azure.monitor",
                     "azure.monitor.query"):
            m.setitem(sys.modules, name, _trip_module(name))
        m.setattr(subprocess, "Popen", _trip_class("process start"))
        m.setattr(subprocess, "run", _trip("process start"))
        from adra.tools import commands, sql_tools
        m.setattr(commands, "run_command", _trip("command run"))
        m.setattr(sql_tools, "run_command", _trip("command run"))
        m.setattr(socket.socket, "connect", _trip("socket connect"))
        m.setattr(socket.socket, "connect_ex", _trip("socket connect"))
        m.setattr(socket, "create_connection", _trip("socket connect"))
        m.setattr(socket, "getaddrinfo", _trip("name lookup"))
        try:
            import httpx
        except ImportError:  # pragma: no cover - httpx is a base dependency
            pass
        else:
            m.setattr(httpx.Client, "send", _trip("http call"))
        m.setattr(os, "environ", TripEnviron())
        yield


def _closed_connectors(settings) -> list:
    """Every remote data connector, built every way, with allow_external false."""
    from adra.connectors import build_connector, get_data_provider
    from adra.connectors.azure import AzureMonitorData
    from adra.connectors.databricks import DatabricksData
    from adra.tools.sql_tools import DatabricksCliData

    return [
        DatabricksData("w1", profile="dev"),
        DatabricksData("w1", host="https://h.example.com", token="fake-token"),
        DatabricksData("w1", credentials=TripSource()),
        DatabricksData(),
        get_data_provider({"provider": "databricks", "warehouse_id": "w1", "profile": "dev"}),
        get_data_provider({"provider": "databricks", "warehouse_id": "w1",
                           "allow_external": False}),
        build_connector({"provider": "databricks", "warehouse_id": "w1"}, settings),
        AzureMonitorData("ws-1"),
        AzureMonitorData("ws-1", credentials=TripSource()),
        AzureMonitorData("ws-1", credential=TripCredential()),
        AzureMonitorData(),
        get_data_provider({"provider": "azure", "workspace_id": "ws-1"}),
        build_connector({"provider": "azure", "workspace_id": "ws-1"}, settings),
        DatabricksCliData("dev", "w1"),
    ]


# --- D2: allow_external false sends nothing ----------------------------------------------


def test_allow_external_false_builds_no_client_reads_no_credential_and_starts_nothing(
        monkeypatch, tmp_path) -> None:
    from adra.tools.probe_tools import ProbeSpec, run_probe

    settings = make_settings(tmp_path, credentials={"databricks": TripSource(),
                                                    "azure": TripSource()})
    with nothing_leaves_the_machine(monkeypatch):
        connectors = _closed_connectors(settings)
        for connector in connectors:
            assert connector.allow_external is False
            health = connector.health()
            assert health.status == "unavailable" and "allow_external" in health.reason
            read = "AppTraces | take 1" if connector.name == "azure" else "SELECT 1"
            with pytest.raises(ExternalCallsDisabled) as caught:
                connector.run_sql(read)
            assert "allow_external" in str(caught.value)
            assert caught.value.connector == connector.name
            result = run_probe(connector, ProbeSpec(id="p01", sql=read))
            assert not result.ran and result.data["failure"]["kind"] == "refused"
            assert "allow_external" in result.reason and not result.findings
            assert "rows" not in result.data


def test_the_factories_report_a_closed_connector_as_unavailable(monkeypatch, tmp_path) -> None:
    from adra.connectors import connector_health

    settings = make_settings(tmp_path)
    with nothing_leaves_the_machine(monkeypatch):
        for binding in ({"provider": "databricks", "warehouse_id": "w1"},
                        {"provider": "azure", "workspace_id": "ws-1"}):
            health = connector_health(binding, settings)
            assert health.status == "unavailable" and "allow_external" in health.reason


def test_the_deprecated_sql_probe_starts_no_process_without_allow_external(monkeypatch) -> None:
    from adra.tools import sql_tools

    with nothing_leaves_the_machine(monkeypatch):
        result = sql_tools._sql_probe("SELECT 1", warehouse_id="w1")
    assert not result.ran and "preflight" in result.data


def test_a_closed_connector_works_without_its_client_library(monkeypatch) -> None:
    """No SDK is needed to refuse: the setting and the guard come first."""
    from adra.connectors import get_data_provider

    for name in ("databricks", "databricks.sdk", "azure", "azure.identity", "azure.monitor",
                 "azure.monitor.query"):
        monkeypatch.setitem(sys.modules, name, None)  # an import of it raises ImportError
    for binding, read in (({"provider": "databricks", "warehouse_id": "w1"}, "SELECT 1"),
                          ({"provider": "azure", "workspace_id": "ws-1"}, "T | take 1")):
        connector = get_data_provider(binding)
        with pytest.raises(ExternalCallsDisabled):
            connector.run_sql(read)
        with pytest.raises(ReadOnlyViolation):
            connector.run_sql("DROP TABLE t" if binding["provider"] == "databricks"
                              else ".drop table T")
        with pytest.raises(RuntimeError, match="pip install"):
            get_data_provider({**binding, "allow_external": True})


def test_the_emulator_never_leaves_the_machine_and_still_guards(monkeypatch) -> None:
    from adra.connectors import get_data_provider

    with nothing_leaves_the_machine(monkeypatch):
        for allow in (False, True):
            data = get_data_provider({"provider": "emulator", "allow_external": allow})
            assert data.run_sql("SELECT COUNT(*) AS n FROM payments_settlement")["rows"] == [[3]]
            for sql in WRITES:
                with pytest.raises(ReadOnlyViolation):
                    data.run_sql(sql)


# --- D2: the guard runs first, whatever allow_external says ------------------------------


@pytest.fixture
def fake_databricks(monkeypatch):
    """A stand-in ``databricks-sdk`` that records clients and statements."""
    state: dict = {"clients": [], "statements": []}

    class StatementState:
        SUCCEEDED = "SUCCEEDED"
        FAILED = "FAILED"

    def answer(statement: str) -> list[list]:
        """Rows shaped like the data tools expect (the first column is ``n``)."""
        if "FROM job_runs" in statement and "MAX(" not in statement:
            return [["ingest", 1, "SUCCESS", 10.0]]
        if "FROM cost_daily" in statement:
            return [["ingest", "2026-12-16", 1.0]]
        if "MAX(" in statement:
            return [["2026-12-16T03:00:00"]]
        return [["1"]]

    class _Execution:
        def execute_statement(self, **kwargs):
            state["statements"].append(kwargs["statement"])
            return types.SimpleNamespace(
                status=types.SimpleNamespace(state=StatementState.SUCCEEDED),
                manifest=types.SimpleNamespace(schema=types.SimpleNamespace(
                    columns=[types.SimpleNamespace(name="n")])),
                result=types.SimpleNamespace(data_array=answer(kwargs["statement"])))

    class _CurrentUser:
        def me(self):
            return types.SimpleNamespace(user_name="dev@example.com")

    class WorkspaceClient:
        def __init__(self, **kwargs):
            state["clients"].append(kwargs)
            self.statement_execution = _Execution()
            self.current_user = _CurrentUser()

    pkg = types.ModuleType("databricks")
    sdk = types.ModuleType("databricks.sdk")
    service = types.ModuleType("databricks.sdk.service")
    sql = types.ModuleType("databricks.sdk.service.sql")
    sdk.WorkspaceClient = WorkspaceClient
    sql.StatementState = StatementState
    pkg.sdk, sdk.service, service.sql = sdk, service, sql
    for name, module in (("databricks", pkg), ("databricks.sdk", sdk),
                         ("databricks.sdk.service", service),
                         ("databricks.sdk.service.sql", sql)):
        monkeypatch.setitem(sys.modules, name, module)
    return state


@pytest.fixture
def fake_azure_monitor(monkeypatch):
    """A stand-in ``azure-monitor-query`` that records the KQL it is sent."""
    state: dict = {"queries": []}

    class LogsQueryStatus:
        SUCCESS = "Success"
        FAILURE = "Failure"

    class LogsQueryClient:
        def __init__(self, credential):
            self.credential = credential

        def query_workspace(self, workspace_id, query, timespan):
            state["queries"].append(query)
            return types.SimpleNamespace(status=LogsQueryStatus.SUCCESS, tables=[
                types.SimpleNamespace(columns=["n"], rows=[[1]])])

    azure = types.ModuleType("azure")
    monitor = types.ModuleType("azure.monitor")
    query = types.ModuleType("azure.monitor.query")
    query.LogsQueryClient, query.LogsQueryStatus = LogsQueryClient, LogsQueryStatus
    azure.monitor, monitor.query = monitor, query
    for name, module in (("azure", azure), ("azure.monitor", monitor),
                         ("azure.monitor.query", query)):
        monkeypatch.setitem(sys.modules, name, module)
    return state


class _Token:
    def get_token(self, *scopes, **kwargs):
        return types.SimpleNamespace(token="t", expires_on=0)


def test_databricks_refuses_a_write_the_same_way_whatever_allow_external_says(
        fake_databricks) -> None:
    from adra.connectors.databricks import DatabricksData

    opened = DatabricksData("w1", profile="dev", allow_external=True)
    closed = DatabricksData("w1", profile="dev")
    for sql in WRITES:
        with pytest.raises(ReadOnlyViolation) as on:
            opened.run_sql(sql)
        with pytest.raises(ReadOnlyViolation) as off:
            closed.run_sql(sql)
        assert str(on.value) == str(off.value)
    assert fake_databricks["statements"] == []
    assert opened.run_sql("SELECT COUNT(*) AS n FROM t") == {"columns": ["n"], "rows": [["1"]]}
    assert fake_databricks["statements"] == ["SELECT COUNT(*) AS n FROM t"]
    assert len(fake_databricks["clients"]) == 1  # only the opened connector built one
    assert opened.health().status == "ok"


def test_azure_monitor_refuses_a_control_command_whatever_allow_external_says(
        fake_azure_monitor) -> None:
    from adra.connectors.azure import AzureMonitorData

    opened = AzureMonitorData("ws-1", credential=_Token(), allow_external=True)
    closed = AzureMonitorData("ws-1", credential=_Token())
    for kql in KQL_WRITES:
        with pytest.raises(ReadOnlyViolation) as on:
            opened.run_sql(kql)
        with pytest.raises(ReadOnlyViolation) as off:
            closed.run_sql(kql)
        assert str(on.value) == str(off.value)
    assert fake_azure_monitor["queries"] == []
    assert opened.run_sql("AppTraces | take 1") == {"columns": ["n"], "rows": [[1]]}
    assert fake_azure_monitor["queries"] == ["AppTraces | take 1"]
    assert opened.health().status == "ok" and closed.health().status == "unavailable"


def test_the_cli_connector_refuses_a_write_before_any_process(monkeypatch) -> None:
    from adra.tools import sql_tools

    started: list = []

    def fake_run(argv, **kwargs):
        started.append(argv)
        body = {"status": {"state": "SUCCEEDED"},
                "manifest": {"schema": {"columns": [{"name": "n"}]}},
                "result": {"data_array": [["1"]]}}
        return types.SimpleNamespace(timed_out=False, exit_code=0, output=json.dumps(body),
                                     duration_ms=1.0)

    monkeypatch.setattr(sql_tools, "run_command", fake_run)
    opened = sql_tools.DatabricksCliData("dev", "w1", allow_external=True)
    closed = sql_tools.DatabricksCliData("dev", "w1")
    for sql in WRITES:
        with pytest.raises(ReadOnlyViolation) as on:
            opened.run_sql(sql)
        with pytest.raises(ReadOnlyViolation) as off:
            closed.run_sql(sql)
        assert str(on.value) == str(off.value)
        refused = sql_tools._sql_probe(sql, warehouse_id="w1", allow_external=True)
        assert not refused.ran and "refused" in refused.reason
    assert started == []
    assert opened.run_sql("SELECT 1") == {"columns": ["n"], "rows": [["1"]]}
    assert len(started) == 1


# --- review of 2026-12-21: entry points, flags and fixed dialects ------------------------

HINT_INSERT = "WITH x AS (SELECT /*+ FOO('*/') */ 1 AS a) INSERT INTO t SELECT a FROM x -- '"
HINT_MERGE = ("WITH s AS (SELECT /*+ FOO('*/') */ 1 AS id) MERGE INTO t USING s ON t.id = s.id "
              "WHEN MATCHED THEN DELETE -- '")


def test_the_review_hint_inputs_never_reach_a_client(fake_databricks, monkeypatch) -> None:
    """F1 through every entry point the review used: the SDK connector, the CLI connector,
    the deprecated probe and the experiment probe runner."""
    from adra.connectors.databricks import DatabricksData
    from adra.tools import sql_tools
    from adra.tools.probe_tools import ProbeSpec, run_probe

    started: list = []
    monkeypatch.setattr(sql_tools, "run_command", lambda argv, **kw: started.append(argv))
    sdk = DatabricksData("w1", profile="dev", allow_external=True)
    cli = sql_tools.DatabricksCliData("dev", "w1", allow_external=True)
    for statement in (HINT_INSERT, HINT_MERGE, "SELECT http_request(conn => 'c')"):
        with pytest.raises(ReadOnlyViolation):
            sdk.run_sql(statement)
        with pytest.raises(ReadOnlyViolation):
            cli.run_sql(statement)
        probe = sql_tools._sql_probe(statement, warehouse_id="w1", allow_external=True)
        assert not probe.ran and probe.data["failure"]["kind"] == "refused"
        result = run_probe(sdk, ProbeSpec(id="h01", sql=statement))
        assert not result.ran and result.data["failure"]["kind"] == "refused"
    assert fake_databricks["statements"] == [] and started == []


COMMENT_INSERT_VT = "WITH x AS (SELECT 1 AS a --c\x0b'\n) INSERT INTO t SELECT a FROM x --'"
COMMENT_INSERT_BS = "WITH x AS (SELECT 1 AS a --c\\\n'\n) INSERT INTO t SELECT a FROM x --'"
COMMENT_DELETE_CR = "WITH x AS (SELECT 1 AS a --c\r'\n) DELETE FROM t WHERE a = 1 --'"


def test_the_re_review_comment_inputs_never_reach_a_client(fake_databricks, monkeypatch) -> None:
    """R1 and R2 of the re-review through the SDK connector, the CLI connector, the
    deprecated probe, the experiment probe runner and the emulator."""
    from adra.connectors import get_data_provider
    from adra.connectors.databricks import DatabricksData
    from adra.tools import sql_tools
    from adra.tools.probe_tools import ProbeSpec, run_probe

    started: list = []
    monkeypatch.setattr(sql_tools, "run_command", lambda argv, **kw: started.append(argv))
    sdk = DatabricksData("w1", profile="dev", allow_external=True)
    cli = sql_tools.DatabricksCliData("dev", "w1", allow_external=True)
    emulator = get_data_provider({"provider": "emulator", "allow_external": False})
    for statement in (COMMENT_INSERT_VT, COMMENT_INSERT_BS, COMMENT_DELETE_CR,
                      "SELECT TRANSFORM(a) USING r'cat' AS (b) FROM t"):
        for connector in (sdk, cli, emulator):
            with pytest.raises(ReadOnlyViolation):
                connector.run_sql(statement)
        probe = sql_tools._sql_probe(statement, warehouse_id="w1", allow_external=True)
        assert not probe.ran and probe.data["failure"]["kind"] == "refused"
        result = run_probe(sdk, ProbeSpec(id="c01", sql=statement))
        assert not result.ran and result.data["failure"]["kind"] == "refused"
    assert fake_databricks["statements"] == [] and started == []
    assert emulator.run_sql("SELECT COUNT(*) AS n FROM payments_settlement")["rows"] == [[3]]


def test_a_kql_lone_cr_never_reaches_azure_monitor(fake_azure_monitor) -> None:
    """S1 of the second re-review through the Azure Monitor connector, open or closed."""
    from adra.connectors.azure import AzureMonitorData

    opened = AzureMonitorData("ws-1", credential=_Token(), allow_external=True)
    closed = AzureMonitorData("ws-1", credential=_Token())
    for kql in ("print a = 1 //c\r@'\n| union workspace('other').AppTraces //'",
                "print a = 1 //c\r@'\n| evaluate python(typeof(*), 'x') //'",
                "print a = 1 //c\r@'\n| union arg('').Resources //'"):
        for connector in (opened, closed):
            with pytest.raises(ReadOnlyViolation):
                connector.run_sql(kql)
    assert fake_azure_monitor["queries"] == []
    assert opened.run_sql("AppTraces // c\r\n| take 1") == {"columns": ["n"], "rows": [[1]]}


NOT_BOOLS = ["false", "False", "0", "no", "true", 0, 1, None, "", [], {}]


@pytest.mark.parametrize("value", NOT_BOOLS, ids=[repr(v) for v in NOT_BOOLS])
def test_a_non_bool_allow_external_or_allow_write_is_a_value_error(value) -> None:
    """F7: only a bool opens a connector; a binding string "false" never enables sending."""
    from adra.connectors import get_data_provider
    from adra.connectors.azure import AzureMonitorData
    from adra.connectors.databricks import DatabricksData
    from adra.connectors.emulator import EmulatorData
    from adra.tools.sql_tools import DatabricksCliData

    builds = [
        lambda **kw: DatabricksData("w1", profile="dev", **kw),
        lambda **kw: AzureMonitorData("ws-1", credential=_Token(), **kw),
        lambda **kw: DatabricksCliData("dev", "w1", **kw),
    ]
    for build in builds:
        with pytest.raises(ValueError, match="allow_external"):
            build(allow_external=value)
        with pytest.raises(ValueError, match="allow_write"):
            build(allow_write=value)
    with pytest.raises(ValueError, match="allow_write"):
        EmulatorData(allow_write=value)
    for binding in ({"provider": "databricks", "warehouse_id": "w1", "profile": "dev"},
                    {"provider": "azure", "workspace_id": "ws-1"},
                    {"provider": "emulator"}):
        with pytest.raises(ValueError, match="allow_external"):
            get_data_provider({**binding, "allow_external": value})


def test_a_binding_string_false_sends_nothing(fake_databricks) -> None:
    from adra.connectors import get_data_provider

    with pytest.raises(ValueError):
        get_data_provider({"provider": "databricks", "warehouse_id": "w1", "profile": "dev",
                           "allow_external": "false"})
    assert fake_databricks["clients"] == [] and fake_databricks["statements"] == []


def test_the_guard_dialect_is_fixed_per_class(fake_databricks, fake_azure_monitor,
                                              monkeypatch) -> None:
    """F8: the guard never reads a mutable instance attribute: ``dialect`` and
    ``allow_write`` are read-only, and even a value forced into the instance dictionary or
    a subclass attribute does not change the guard."""
    from adra.connectors.azure import AzureMonitorData
    from adra.connectors.databricks import DatabricksData
    from adra.connectors.emulator import EmulatorData
    from adra.tools import sql_tools

    monkeypatch.setattr(sql_tools, "run_command", _trip("command run"))
    sdk = DatabricksData("w1", profile="dev", allow_external=True)
    azure = AzureMonitorData("ws-1", credential=_Token(), allow_external=True)
    cases = [(sdk, "kql", "DELETE FROM t"),
             (EmulatorData(), "kql", "DELETE FROM payments_settlement"),
             (sql_tools.DatabricksCliData("dev", "w1", allow_external=True), "kql",
              "DELETE FROM t"),
             (azure, "sql", "table('T') | evaluate python(typeof(*), 'x')")]
    for connector, other, write in cases:
        name = type(connector).__name__
        with pytest.raises(AttributeError):
            connector.dialect = other
        with pytest.raises(AttributeError):
            connector.allow_write = True
        connector.__dict__["dialect"] = other          # forced past the property
        connector.__dict__["allow_write"] = True
        assert connector.allow_write is False, name
        with pytest.raises(ReadOnlyViolation):
            connector.run_sql(write)
    assert fake_databricks["statements"] == [] and fake_azure_monitor["queries"] == []

    class Relabelled(DatabricksData):
        dialect = "kql"

    relabelled = Relabelled("w1", profile="dev", allow_external=True)
    with pytest.raises(ReadOnlyViolation):
        relabelled.run_sql("DROP TABLE t")
    assert fake_databricks["statements"] == []
    assert DatabricksData("w1", profile="dev", allow_external=True,
                          allow_write=True).allow_write is True


# --- D3: allow_write ---------------------------------------------------------------------


def _data_connector_classes() -> list[type]:
    from adra.connectors.azure import AzureMonitorData
    from adra.connectors.databricks import DatabricksData
    from adra.connectors.emulator import EmulatorData
    from adra.tools.sql_tools import DatabricksCliData

    return [DatabricksData, AzureMonitorData, EmulatorData, DatabricksCliData]


def test_allow_write_is_a_keyword_only_argument_false_by_default() -> None:
    for cls in _data_connector_classes():
        param = inspect.signature(cls.__init__).parameters["allow_write"]
        assert param.default is False and param.kind is inspect.Parameter.KEYWORD_ONLY, cls


def test_allow_write_given_in_code_lifts_only_the_read_guard(fake_databricks) -> None:
    from adra.connectors.databricks import DatabricksData
    from adra.connectors.emulator import EmulatorData

    writer = DatabricksData("w1", profile="dev", allow_external=True, allow_write=True)
    writer.run_sql("DELETE FROM t")
    assert fake_databricks["statements"] == ["DELETE FROM t"]
    closed_writer = DatabricksData("w1", profile="dev", allow_write=True)
    with pytest.raises(ExternalCallsDisabled):
        closed_writer.run_sql("DELETE FROM t")  # allow_external false still sends nothing
    # the emulator's seeded warehouse stays query-only even past the guard
    with pytest.raises(sqlite3.OperationalError):
        EmulatorData(allow_write=True).run_sql("DELETE FROM payments_settlement")


def test_a_binding_never_sets_allow_write(fake_databricks, fake_azure_monitor) -> None:
    from adra.connectors import get_data_provider
    from adra.connectors.credentials import StaticCredentialSource

    bearer = StaticCredentialSource("fake-bearer", kind="bearer")
    cases = [
        ({"provider": "emulator", "allow_write": True}, "DELETE FROM payments_settlement",
         None),
        ({"provider": "databricks", "warehouse_id": "w1", "profile": "dev",
          "allow_external": True, "allow_write": True}, "DELETE FROM t", None),
        ({"provider": "azure", "workspace_id": "ws-1", "allow_external": True,
          "allow_write": True}, ".drop table T", bearer),
    ]
    for binding, write, credentials in cases:
        connector = get_data_provider(binding, credentials)
        assert connector.allow_write is False, binding["provider"]
        with pytest.raises(ReadOnlyViolation):
            connector.run_sql(write)
    assert fake_databricks["statements"] == [] and fake_azure_monitor["queries"] == []


def test_no_environment_variable_sets_allow_write() -> None:
    from adra.config import load_settings
    from adra.connectors import data_provider_of

    settings = load_settings(environ={"ADRA_ALLOW_WRITE": "1", "ADRA_ALLOW_EXTERNAL": "1"},
                             dotenv=None)
    assert not hasattr(settings, "allow_write")
    assert "allow_write" not in settings.public_dict()
    settings.data_provider = {"provider": "emulator", "allow_write": True}
    assert data_provider_of(settings).allow_write is False


_WRITE_NAMES = ("allow_write", "_allow_write")


def _is_flag_check(node: ast.AST) -> bool:
    """``require_flag("allow_write", <forwarded>)``: the validation of the caller's value."""
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "require_flag" and len(node.args) == 2
            and isinstance(node.args[0], ast.Constant) and node.args[0].value == "allow_write"
            and _forwarded(node.args[1]))


def _forwarded(node: ast.AST) -> bool:
    """``allow_write`` forwarded from a parameter or an attribute of the same name, as is
    or through ``bool(...)`` or the ``require_flag`` validation."""
    if isinstance(node, ast.Name) and node.id == "allow_write":
        return True
    if isinstance(node, ast.Attribute) and node.attr in _WRITE_NAMES:
        return True
    if _is_flag_check(node):
        return True
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "bool" and len(node.args) == 1 and _forwarded(node.args[0]))


def test_no_adra_code_path_sets_allow_write() -> None:
    """Every ``allow_write`` in the package and the skill scripts forwards the caller's own
    argument; nothing passes True, reads it from a binding or reads an environment variable
    for it. The stored value (``_allow_write``) is assigned only from that argument."""
    offenders: list[str] = []
    scripts = REPO / "skills" / "adra-applied" / "scripts"
    for path in sorted([*PACKAGE.rglob("*.py"), *scripts.glob("*.py")]):
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(REPO).as_posix()
        if "ALLOW_WRITE" in text:
            offenders.append(f"{rel}: names an ALLOW_WRITE variable")
        tree = ast.parse(text)
        checked = {id(n.args[0]) for n in ast.walk(tree) if _is_flag_check(n)}
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg == "allow_write" \
                    and not _forwarded(node.value):
                offenders.append(f"{rel}:{node.value.lineno}: allow_write={ast.unparse(node.value)}")
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    named = (isinstance(target, ast.Attribute) and target.attr in _WRITE_NAMES) \
                        or (isinstance(target, ast.Name) and target.id in _WRITE_NAMES)
                    if named and node.value is not None and not _forwarded(node.value):
                        offenders.append(f"{rel}:{node.lineno}: assigns allow_write")
            if isinstance(node, ast.Constant) and node.value == "allow_write" \
                    and id(node) not in checked:
                offenders.append(f"{rel}:{node.lineno}: reads 'allow_write' by name")
    assert offenders == []


@pytest.fixture
def recorded_builds(monkeypatch, fake_databricks):
    """Every data connector the engine builds, with the keyword arguments it was given."""
    from adra.connectors import databricks, emulator

    built: list[tuple[str, dict, object]] = []

    def recording(module, attr):
        real = getattr(module, attr)

        class Recording(real):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                built.append((attr, dict(kwargs), self))

        monkeypatch.setattr(module, attr, Recording)

    recording(emulator, "EmulatorData")
    recording(databricks, "DatabricksData")
    return built


@pytest.mark.parametrize("binding", [
    {"provider": "emulator", "allow_write": True},
    {"provider": "databricks", "warehouse_id": "w1", "allow_external": True,
     "allow_write": True},
], ids=["emulator", "databricks"])
def test_the_experiment_skill_and_every_data_tool_build_connectors_without_allow_write(
        binding, recorded_builds, fake_databricks, tmp_path) -> None:
    from adra.run import run_skill
    from adra.tools.registry import DATA_TOOLS, TOOLS

    model = ScriptedModel({"probe_plan": [json.dumps({"probes": [
        {"id": "m01", "sql": "DELETE FROM payments_settlement", "purpose": "a planned write"},
        {"id": "m02", "sql": "SELECT COUNT(*) AS n FROM payments_settlement"}]})]})
    settings = make_settings(tmp_path, data_provider=binding)
    result = run_skill("experiment", {"slug": "s", "question": "q", "probes": [
        {"id": "p01", "sql": "UPDATE payments_settlement SET status = 'ok'"}]},
        settings=settings, model=model)
    tools = {ev.payload.name: ev.payload for ev in events_of(result, "tool.result")}
    for name in ("probe_p01", "probe_m01"):
        assert not tools[name].ran and tools[name].data["failure"]["kind"] == "refused"
    assert tools["probe_m02"].ran

    arguments = {
        "data_row_count": {"table": "payments_settlement"},
        "data_null_check": {"table": "payments_settlement", "column": "status"},
        "data_unique_check": {"table": "payments_settlement", "column": "id"},
        "data_range_check": {"table": "payments_settlement", "column": "amount", "min": 0,
                             "max": 1000},
        "data_freshness": {"table": "job_runs", "column": "started_at",
                           "now": "2026-12-16T04:00:00+00:00"},
        "job_runs_health": {},
        "cost_by_resource": {},
    }
    assert set(arguments) == set(DATA_TOOLS)
    for name, args in arguments.items():
        TOOLS[name].call(args, settings)
    for skill in ("data_validation", "production_health", "cost_review"):
        run_skill(skill, settings=settings)

    assert recorded_builds, "the engine built no data connector"
    for _, kwargs, connector in recorded_builds:
        assert kwargs.get("allow_write", False) is False
        assert connector.allow_write is False
    assert not any(s.lstrip().upper().startswith(("DELETE", "UPDATE"))
                   for s in fake_databricks["statements"])
