"""Spec 6: ``python -m adra context select`` and ``python -m adra context evaluate``."""

from __future__ import annotations

import json

import pytest


def _main(argv):
    from adra.__main__ import main

    return main(argv)


def _query_file(tmp_path, **over):
    document = {"task": "after the backfill completes, unpause the live job",
                "budget_tokens": 4000, "environment": "prod", "action_classes": ["deploy"]}
    document.update(over)
    path = tmp_path / "query.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_context_select_prints_a_selection(tmp_path, capsys):
    from adra.context import ContextSelection

    code = _main(["context", "select", "--query", str(_query_file(tmp_path)),
                  "--method", "bm25"])
    out = capsys.readouterr().out
    assert code == 0
    selection = ContextSelection.model_validate_json(out)
    assert selection.status == "selected"
    assert selection.method.name == "bm25"
    assert selection.corpus is not None


def test_context_select_accepts_inline_json(capsys):
    code = _main(["context", "select", "--query",
                  '{"task": "write the release notes", "budget_tokens": 3000}',
                  "--method", "scope_table"])
    assert code == 0
    assert json.loads(capsys.readouterr().out)["method"]["name"] == "scope_table"


def test_context_select_fails_closed_with_exit_code_2(tmp_path, capsys):
    path = _query_file(tmp_path, budget_tokens=5, workspace="platform",
                       repository="ingest-pipelines", task_type="deploy")
    code = _main(["context", "select", "--query", str(path), "--method", "scope_table"])
    out = json.loads(capsys.readouterr().out)
    assert code == 2
    assert out["status"] == "fail_closed"
    assert all(item["mandatory"] for item in out["selected"])


def test_context_select_refuses_a_bad_query(capsys):
    code = _main(["context", "select", "--query", '{"budget_tokens": 10}'])
    assert code == 1
    assert "query" in capsys.readouterr().err


def test_context_evaluate_writes_the_results_and_the_summary(tmp_path, capsys):
    out = tmp_path / "smoke.json"
    code = _main(["context", "evaluate", "--arms", "scope_table,static_set,bm25+scope",
                  "--out", str(out), "--resamples", "50", "--tasks", "60"])
    printed = capsys.readouterr().out
    assert code == 0
    results = json.loads(out.read_text(encoding="utf-8"))
    assert [a["name"] for a in results["arms"]] == ["scope_table", "static_set", "bm25+scope"]
    assert out.with_suffix(".md").is_file()
    assert "wall time" in printed


def test_context_evaluate_refuses_an_unknown_arm(tmp_path, capsys):
    code = _main(["context", "evaluate", "--arms", "nonsense", "--out",
                  str(tmp_path / "x.json")])
    assert code == 1
    assert "unknown arm" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [["context"], ["context", "select"]])
def test_context_subcommands_need_their_arguments(argv):
    with pytest.raises(SystemExit):
        _main(argv)
