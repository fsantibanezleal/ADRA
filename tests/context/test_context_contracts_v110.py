"""Spec 3 and 4: the ``adra-context`` 1.1.0 additions (conformal record, preflight record,
compressed units) with every 1.0.0 example still valid, and the new ``adra-plan-gate``
1.0.0 contract: schema, examples, exporter check, and every example validating and
loading."""

from __future__ import annotations

import importlib.util
import json
import sys

import pytest
from _helpers import REPO_ROOT

jsonschema = pytest.importorskip("jsonschema")

CONTRACTS = REPO_ROOT / "docs" / "contracts"
CONTEXT_SCHEMA = CONTRACTS / "adra-context.schema.json"
GATE_SCHEMA = CONTRACTS / "adra-plan-gate.schema.json"
GATE_EXAMPLES = CONTRACTS / "examples" / "plan_gate"
CONTEXT_EXAMPLES = CONTRACTS / "examples" / "context"
V100 = REPO_ROOT / "tests" / "data" / "context" / "v1_0_0"
EXPORTER = REPO_ROOT / "scripts" / "export_context_schema.py"

CONTEXT_KINDS = {"rule_unit": "RuleUnit", "context_query": "ContextQuery",
                 "context_selection": "ContextSelection", "context_task": "ContextTask",
                 "corpus_manifest": "CorpusManifest"}
GATE_KINDS = {"plan": "Plan", "standing_order": "StandingOrder", "gate_rule": "GateRule",
              "gate_decision": "GateDecision", "tool_call": "ToolCall",
              "approved_plan": "ApprovedPlan", "conformance_decision": "ConformanceDecision",
              "gate_scenario": "GateScenario"}


def _exporter():
    spec = importlib.util.spec_from_file_location("export_context_schema_v110", EXPORTER)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _validator(schema_file, defn):
    schema = json.loads(schema_file.read_text(encoding="utf-8"))
    return jsonschema.Draft202012Validator(
        {"$schema": schema["$schema"], "$defs": schema["$defs"], "$ref": f"#/$defs/{defn}"})


def test_context_contract_is_1_1_0_and_names_the_new_parts():
    from adra.context import CONTRACT, CONTRACT_VERSION

    assert CONTRACT_VERSION == "1.1.0" and CONTRACT == "adra-context 1.1.0"
    schema = json.loads(CONTEXT_SCHEMA.read_text(encoding="utf-8"))
    assert schema["x-contract"]["version"] == "1.1.0"
    for name in ("ConformalRecord", "PreflightRecord", "CompressedUnit", "ConformalParams"):
        assert name in schema["$defs"], name
    selection = schema["$defs"]["ContextSelection"]["properties"]
    assert {"conformal", "preflight", "compressed"} <= set(selection)


def test_every_1_0_0_example_still_validates_and_loads():
    import adra.context as ctx

    files = sorted(V100.glob("*.json"))
    assert len(files) == 8
    for path in files:
        prefix = next(p for p in CONTEXT_KINDS if path.stem.startswith(p))
        document = json.loads(path.read_text(encoding="utf-8"))
        errors = list(_validator(CONTEXT_SCHEMA, CONTEXT_KINDS[prefix]).iter_errors(document))
        assert not errors, f"{path.name}: {errors[0].message}"
        loaded = getattr(ctx, CONTEXT_KINDS[prefix]).model_validate(document)
        if hasattr(loaded, "contract"):
            assert loaded.contract == "adra-context 1.0.0"


def test_the_new_context_examples_cover_the_conformal_outcomes():
    names = {p.name for p in CONTEXT_EXAMPLES.glob("*.json")}
    for name in ("context_selection.conformal.json",
                 "context_selection.conformal_compressed.json"):
        assert name in names
    compressed = json.loads((CONTEXT_EXAMPLES / "context_selection.conformal_compressed.json")
                            .read_text(encoding="utf-8"))
    assert compressed["preflight"]["outcome"] == "compressed"
    assert compressed["compressed"]


def test_plan_gate_contract_identity_and_schema():
    from adra.context.plan_gate import CONTRACT, plan_gate_schema

    assert CONTRACT == "adra-plan-gate 1.0.0"
    schema = json.loads(GATE_SCHEMA.read_text(encoding="utf-8"))
    assert schema == plan_gate_schema()
    assert schema["x-contract"] == {"name": "adra-plan-gate", "version": "1.0.0",
                                    "owner": "adra/context/plan_gate/models.py"}
    for defn in GATE_KINDS.values():
        assert defn in schema["$defs"], defn


def test_every_plan_gate_example_validates_and_loads():
    import adra.context.plan_gate as gate

    files = sorted(GATE_EXAMPLES.glob("*.json"))
    assert files, "no example under docs/contracts/examples/plan_gate"
    seen = set()
    for path in files:
        prefix = max((p for p in GATE_KINDS if path.stem.startswith(p)), key=len)
        seen.add(prefix)
        document = json.loads(path.read_text(encoding="utf-8"))
        errors = list(_validator(GATE_SCHEMA, GATE_KINDS[prefix]).iter_errors(document))
        assert not errors, f"{path.name}: {errors[0].message}"
        getattr(gate, GATE_KINDS[prefix]).model_validate(document)
    assert seen == set(GATE_KINDS)
    decisions = {p.name: json.loads(p.read_text(encoding="utf-8"))
                 for p in GATE_EXAMPLES.glob("gate_decision*.json")}
    assert {d["status"] for d in decisions.values()} == {"approved", "blocked"}
    conformance = [json.loads(p.read_text(encoding="utf-8"))
                   for p in GATE_EXAMPLES.glob("conformance_decision*.json")]
    assert {d["status"] for d in conformance} == {"allow", "deny"}


def test_the_exporter_check_covers_both_contracts():
    exporter = _exporter()
    assert exporter.main(["--check"]) == 0
    rendered = exporter.rendered()
    assert GATE_SCHEMA in rendered and CONTEXT_SCHEMA in rendered
    assert any(p.parent == GATE_EXAMPLES for p in rendered)


def test_the_exporter_check_fails_on_a_stale_plan_gate_file(tmp_path, monkeypatch):
    exporter = _exporter()
    stale = tmp_path / "adra-plan-gate.schema.json"
    stale.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(exporter, "GATE_SCHEMA_FILE", stale)
    assert exporter.main(["--check"]) == 1


def test_plan_gate_models_refuse_unknown_fields_and_bad_values():
    from pydantic import ValidationError

    from adra.context.plan_gate import Plan, PlanStep, RuleCheck, StepMatcher

    with pytest.raises(ValidationError):
        PlanStep(id="s1", action_class="delete", tool="x")
    with pytest.raises(ValidationError):
        Plan(id="p", steps=(PlanStep(id="s1", action_class="read", tool="x"),
                            PlanStep(id="s1", action_class="read", tool="y")))
    with pytest.raises(ValidationError):
        RuleCheck(kind="require_before", trigger=StepMatcher(), violation_type="sequence",
                  remediation="r")
    with pytest.raises(ValidationError):
        Plan.model_validate({"id": "p", "unknown": 1})
