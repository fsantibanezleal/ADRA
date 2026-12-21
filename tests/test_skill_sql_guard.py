"""The ``adra-applied`` skill scripts that send SQL to a warehouse apply ADRA's read guard
(review of 2026-12-21, F3).

The scripts are standard library only and never import ``adra``, so the guard is vendored:
``skills/adra-applied/scripts/_readonly.py`` is a byte-equal copy of
``adra/connectors/readonly.py``, checked here. ``sql_probe.py`` refuses a statement the
guard refuses before ``run_cmd`` in every mode (fixture, dry-run, live). ``preflight.py``
accepts ``--catalog`` and ``--schema`` only as identifiers and ``--group`` only as a plain
principal name, renders them quoted, and passes every statement it builds through the guard
before ``run_cmd``.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import Iterator

import pytest
from _helpers import REPO_ROOT

SCRIPTS = REPO_ROOT / "skills" / "adra-applied" / "scripts"
SOURCE = REPO_ROOT / "adra" / "connectors" / "readonly.py"
VENDORED = SCRIPTS / "_readonly.py"

REVIEW_STATEMENTS = [
    "WITH x AS (SELECT /*+ FOO('*/') */ 1 AS a) INSERT INTO t SELECT a FROM x -- '",
    "SELECT /*+ FOO('*/') */ 1; DROP TABLE t -- '",
    "SELECT http_request(conn => 'c', method => 'POST', path => '/x')",
    "SELECT secret('scope', 'key')",
    "SELECT `http_request`(conn => 'c', method => 'POST', path => '/x')",
    "WITH x AS (SELECT 1 AS [a'b]) DELETE FROM t WHERE EXISTS (SELECT 1 AS [c'd])",
    "DROP TABLE t",
    "SELECT 1; DELETE FROM t",
    # re-review: a -- comment Spark ends later than the old guard did, a raw-literal
    # script transform, a remote query
    "WITH x AS (SELECT 1 AS a --c\x0b'\n) INSERT INTO t SELECT a FROM x --'",
    "WITH x AS (SELECT 1 AS a --c\\\n'\n) INSERT INTO t SELECT a FROM x --'",
    "SELECT TRANSFORM(a) USING r'cat' AS (b) FROM t",
    "SELECT * FROM remote_query('conn', database => 'db', query => 'DELETE FROM t RETURNING *')",
    # second re-review: an Auto Loader checkpoint read by storage path
    "SELECT * FROM cloud_files_state('/x')",
]


def test_the_vendored_guard_is_byte_equal_to_the_engine_guard() -> None:
    assert VENDORED.read_bytes() == SOURCE.read_bytes(), (
        "skills/adra-applied/scripts/_readonly.py must be a byte-equal copy of "
        "adra/connectors/readonly.py; copy the file again after changing the guard")


def test_no_skill_script_imports_adra() -> None:
    for script in sorted(SCRIPTS.glob("*.py")):
        text = script.read_text(encoding="utf-8")
        assert "import adra" not in text and "from adra" not in text, script.name


@pytest.fixture
def load_script(monkeypatch) -> Iterator:
    """Load a skill script as a module (its own ``sys.path`` insertion is undone after)."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    loaded: list[str] = []

    def load(name: str):
        module_name = f"adra_skill_{name}"
        spec = importlib.util.spec_from_file_location(module_name, SCRIPTS / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        loaded.append(module_name)
        return module

    yield load
    for name in ("_common", "_readonly", *loaded):
        sys.modules.pop(name, None)


def _run_main(module, monkeypatch, capsys, *argv: str) -> tuple[int, dict, list]:
    """Run ``module.main()`` with ``argv``; ``run_cmd`` is recorded, never executed."""
    calls: list = []

    def fake_run_cmd(args, cwd=None, timeout=120, shell=False):
        calls.append(list(args))
        body = {"status": {"state": "SUCCEEDED"},
                "manifest": {"schema": {"columns": [{"name": "n"}]}},
                "result": {"data_array": [["true"]]}}
        return {"cmd": " ".join(args), "returncode": 0, "stdout": json.dumps(body),
                "stderr": ""}

    monkeypatch.setattr(module.c, "run_cmd", fake_run_cmd)
    monkeypatch.setattr(sys, "argv", [f"{module.__name__}.py", *argv])
    code = module.main()
    out = json.loads(capsys.readouterr().out)
    return code, out, calls


@pytest.mark.parametrize("statement", REVIEW_STATEMENTS)
@pytest.mark.parametrize("mode", ["live", "dry-run", "fixture"])
def test_sql_probe_refuses_before_any_command(statement, mode, load_script, monkeypatch,
                                              capsys) -> None:
    sql_probe = load_script("sql_probe")
    argv = ["--statement", statement, "--profile", "dev"]
    if mode == "live":
        argv += ["--warehouse-id", "w1", "--allow-external"]
    elif mode == "fixture":
        argv += ["--fixture", json.dumps({"state": "SUCCEEDED", "columns": ["n"],
                                          "rows": [[1]]})]
    code, out, calls = _run_main(sql_probe, monkeypatch, capsys, *argv)
    assert calls == []
    assert code == 2 and out["ran"] is False and out["findings"] == []
    assert out["reason"].startswith("refused: ")
    assert out["data"]["failure"]["kind"] == "refused"
    assert statement.strip() not in out["reason"]


def test_sql_probe_sends_one_read_statement(load_script, monkeypatch, capsys) -> None:
    sql_probe = load_script("sql_probe")
    code, out, calls = _run_main(sql_probe, monkeypatch, capsys, "--statement",
                                 "SELECT COUNT(*) AS n FROM main.default.t", "--warehouse-id",
                                 "w1", "--allow-external")
    assert code == 0 and out["ran"] is True and out["data"]["rows"] == [["true"]]
    assert len(calls) == 1
    payload = json.loads(calls[0][calls[0].index("--json") + 1])
    assert payload["statement"] == "SELECT COUNT(*) AS n FROM main.default.t"


@pytest.mark.parametrize(("flag", "value"), [
    ("--group", "x') OR true --"),
    ("--group", "a'b"),
    ("--group", "a\\b"),
    ("--group", "a;b"),
    ("--catalog", "main; DROP TABLE t"),
    ("--catalog", "main`x"),
    ("--catalog", "dev-catalog"),
    ("--schema", "s; DELETE FROM t"),
    ("--schema", "s s"),
])
def test_preflight_refuses_a_name_that_is_not_an_identifier(flag, value, load_script,
                                                            monkeypatch, capsys) -> None:
    preflight = load_script("preflight")
    argv = ["--profile", "dev", "--warehouse-id", "w1", "--catalog", "main", "--schema",
            "default", "--table", "t", "--group", "readers", "--allow-external"]
    argv[argv.index(flag) + 1] = value
    code, out, calls = _run_main(preflight, monkeypatch, capsys, *argv)
    assert calls == []
    assert code == 2 and out["ran"] is False and out["findings"] == []
    assert out["reason"].startswith(f"refused: {flag}")
    assert value not in out["reason"]


def test_preflight_quotes_valid_names_and_guards_every_statement(load_script, monkeypatch,
                                                                 capsys) -> None:
    preflight = load_script("preflight")
    _, out, calls = _run_main(preflight, monkeypatch, capsys, "--profile", "dev",
                              "--warehouse-id", "w1", "--catalog", "main", "--schema",
                              "default", "--table", "t", "--group", "data readers-01",
                              "--allow-external")
    statements = [json.loads(call[call.index("--json") + 1])["statement"]
                  for call in calls if "--json" in call]
    assert statements == ["SHOW CATALOGS", "SHOW SCHEMAS IN `main`",
                          "SHOW TABLES IN `main`.`default`",
                          "SELECT is_member('data readers-01')"]
    for statement in statements:
        assert preflight._readonly.check_sql(statement) is None, statement
    assert out["ran"] is True


def test_preflight_never_sends_a_statement_the_guard_refuses(load_script, monkeypatch,
                                                             capsys) -> None:
    preflight = load_script("preflight")
    calls: list = []
    monkeypatch.setattr(preflight.c, "run_cmd",
                        lambda args, **kw: calls.append(args) or {"stdout": "{}"})
    with pytest.raises(PermissionError):
        preflight._stmt("dev", "w1", "SHOW SCHEMAS IN main; DROP TABLE t")
    assert calls == []
