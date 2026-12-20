"""Spec 9: ``python -m adra context select --method conformal``, ``context gate``,
``context check-call`` and ``context evaluate`` with the new arms."""

from __future__ import annotations

import json

import pytest
from _context_doubles import HashingTestEmbedder
from _plan_gate_fixtures import compliant_release_plan, plan, release_rules, step


def _main(argv):
    from adra.__main__ import main

    return main(argv)


def _write(tmp_path, name, document):
    path = tmp_path / name
    path.write_text(document if isinstance(document, str) else json.dumps(document),
                    encoding="utf-8")
    return path


def _dump(models):
    return [m.model_dump(mode="json") for m in models]


@pytest.fixture
def offline_settings(monkeypatch):
    """The CLI builds its settings once; give it the test embedder (no model download)."""
    import adra.context.settings as settings_module
    from adra.context import ContextSettings

    monkeypatch.setattr(settings_module, "load_context_settings",
                        lambda **_: ContextSettings(embedder=HashingTestEmbedder()))


def test_select_conformal_prints_the_conformal_record(tmp_path, capsys, offline_settings):
    query = _write(tmp_path, "q.json", {"task": "after the backfill completes, unpause the "
                                                "live job", "budget_tokens": 8000,
                                        "environment": "prod", "repository": "ingest-orders",
                                        "action_classes": ["read", "write"]})
    code = _main(["context", "select", "--query", str(query), "--method", "conformal",
                  "--base", "bm25", "--alpha", "0.2"])
    out = json.loads(capsys.readouterr().out)
    assert code in (0, 2)
    assert out["contract"] == "adra-context 1.1.0"
    assert out["method"]["name"] == "conformal"
    assert out["conformal"]["alpha"] == 0.2 and out["conformal"]["base"] == "bm25"
    assert out["preflight"]["outcome"] in ("fits", "split_required", "compressed", "escalate")
    assert code == (0 if out["preflight"]["outcome"] == "fits" else 2)


def test_select_refuses_conformal_options_on_another_method(capsys):
    code = _main(["context", "select", "--query", '{"task": "x", "budget_tokens": 10}',
                  "--method", "bm25", "--alpha", "0.2"])
    assert code == 1
    assert "conformal" in capsys.readouterr().err


def test_gate_approves_blocks_and_writes_the_approved_plan(tmp_path, capsys):
    rules = _write(tmp_path, "rules.json", _dump(release_rules()))
    orders = _write(tmp_path, "orders.json", [])
    good = _write(tmp_path, "good.json", compliant_release_plan().model_dump(mode="json"))
    approved_out = tmp_path / "approved.json"
    code = _main(["context", "gate", "--plan", str(good), "--rules", str(rules),
                  "--orders", str(orders), "--approved-out", str(approved_out)])
    decision = json.loads(capsys.readouterr().out)
    assert code == 0 and decision["status"] == "approved"
    assert json.loads(approved_out.read_text(encoding="utf-8"))["decision_status"] == "approved"
    bad = _write(tmp_path, "bad.json",
                 plan(step("s1", "write", "edit_file")).model_dump(mode="json"))
    code = _main(["context", "gate", "--plan", str(bad), "--rules", str(rules)])
    decision = json.loads(capsys.readouterr().out)
    assert code == 2 and decision["status"] == "blocked"
    assert decision["violations"][0]["rule_id"] == "adra:order-provenance"


def test_gate_refuses_an_invalid_plan(tmp_path, capsys):
    rules = _write(tmp_path, "rules.json", [])
    code = _main(["context", "gate", "--plan", '{"id": "p", "steps": "nope"}',
                  "--rules", str(rules)])
    assert code == 1
    assert "plan" in capsys.readouterr().err


def test_check_call_allows_and_denies(tmp_path, capsys):
    from adra.context.plan_gate import approve, gate

    p = compliant_release_plan()
    approved = approve(p, release_rules(), gate(p, release_rules()))
    plan_file = _write(tmp_path, "approved.json", approved.model_dump(mode="json"))
    call = {"id": "c1", "tool": "list_jobs", "action_class": "read",
            "target": {"repository": "ingest-orders", "environment": "prod",
                       "workspace": "platform"}}
    code = _main(["context", "check-call", "--plan", str(plan_file), "--call",
                  json.dumps(call)])
    decision = json.loads(capsys.readouterr().out)
    assert code == 0 and decision["status"] == "allow" and decision["matched_step"] == "s1"
    deviating = dict(call, id="c2", tool="edit_file", action_class="write")
    code = _main(["context", "check-call", "--plan", str(plan_file), "--call",
                  json.dumps(deviating)])
    decision = json.loads(capsys.readouterr().out)
    assert code == 2 and decision["status"] == "deny" and decision["requires_replan"]


def test_check_call_takes_only_an_approved_plan(tmp_path, capsys):
    plan_file = _write(tmp_path, "plan.json", compliant_release_plan().model_dump(mode="json"))
    code = _main(["context", "check-call", "--plan", str(plan_file), "--call",
                  '{"id": "c1", "tool": "list_jobs", "action_class": "read"}'])
    assert code == 1
    assert "approved plan" in capsys.readouterr().err


def test_evaluate_runs_the_gate_arms(tmp_path, capsys):
    out = tmp_path / "gate.json"
    arms = "plan_gate,agentspec_runtime,policyguard_verifier"
    code = _main(["context", "evaluate", "--arms", arms, "--out", str(out),
                  "--resamples", "50"])
    printed = capsys.readouterr().out
    assert code == 0
    results = json.loads(out.read_text(encoding="utf-8"))
    names = [a["name"] for a in results["gate"]["arms"]]
    assert names == ["plan_gate", "agentspec_runtime", "policyguard_verifier"]
    assert results["arms"] == []
    assert out.with_suffix(".md").is_file()
    assert "policyguard_verifier: not run" in printed
    assert "wall time" in printed
