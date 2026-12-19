"""Spec 1: the ``adra-context`` 1.0.0 contract (models, JSON Schema, examples, exporter
check) and the corpus loader."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
from datetime import UTC, datetime

import pytest
from _context_fixtures import rule
from _helpers import REPO_ROOT
from pydantic import ValidationError

jsonschema = pytest.importorskip("jsonschema")

SCHEMA_FILE = REPO_ROOT / "docs" / "contracts" / "adra-context.schema.json"
EXAMPLES = REPO_ROOT / "docs" / "contracts" / "examples" / "context"
EXPORTER = REPO_ROOT / "scripts" / "export_context_schema.py"
CORPUS = REPO_ROOT / "adra" / "data" / "context_corpus"

# Example file prefix -> the $defs entry and the model that loads it.
KINDS = {
    "rule_unit": "RuleUnit",
    "context_query": "ContextQuery",
    "context_selection": "ContextSelection",
    "context_task": "ContextTask",
    "corpus_manifest": "CorpusManifest",
}


def _exporter():
    spec = importlib.util.spec_from_file_location("export_context_schema", EXPORTER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _validator(defn: str):
    schema = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
    sub = {"$schema": schema["$schema"], "$defs": schema["$defs"],
           "$ref": f"#/$defs/{defn}"}
    return jsonschema.Draft202012Validator(sub)


def test_contract_identity():
    from adra.context import CONTRACT_NAME, CONTRACT_VERSION

    assert CONTRACT_NAME == "adra-context"
    assert CONTRACT_VERSION == "1.0.0"


def test_rule_unit_validates_and_refuses_bad_values():
    from adra.context import RuleUnit

    unit = rule("r-1", "body", environments=("prod",))
    again = RuleUnit.model_validate_json(unit.model_dump_json())
    assert again == unit
    data = unit.model_dump(mode="json")
    with pytest.raises(ValidationError):
        RuleUnit.model_validate({**data, "unknown_field": 1})
    with pytest.raises(ValidationError):
        RuleUnit.model_validate({**data, "path": "/etc/rules.md"})
    with pytest.raises(ValidationError):
        RuleUnit.model_validate({**data, "path": "../outside.md"})
    with pytest.raises(ValidationError):
        RuleUnit.model_validate({**data, "path": "C:/rules.md"})
    with pytest.raises(ValidationError):
        RuleUnit.model_validate({**data, "source_kind": "tweet"})
    with pytest.raises(ValidationError):
        RuleUnit.model_validate({**data, "scope": {"action_classes": ["delete"]}})


def test_every_source_kind_and_action_class_is_declared():
    from adra.context import ACTION_CLASSES, REASON_CLASSES, SCOPE_DIMENSIONS, SOURCE_KINDS

    assert set(SOURCE_KINDS) == {
        "memory_fact", "topic_page", "index_entry", "instruction_file", "rules_file",
        "incident", "adr", "agent_definition", "rubric_item", "convention", "wiki_page"}
    assert set(ACTION_CLASSES) == {"read", "write", "deploy", "promote", "comment", "message"}
    assert set(REASON_CLASSES) == {"scope_match", "lexical_trigger", "semantic_trigger",
                                   "sequence_rule", "action_class"}
    assert SCOPE_DIMENSIONS == ("workspaces", "repositories", "task_types", "environments",
                                "action_classes")


def test_query_budget_is_not_negative():
    from adra.context import ContextQuery

    with pytest.raises(ValidationError):
        ContextQuery(task="x", budget_tokens=-1)


def test_schema_file_is_current():
    exporter = _exporter()
    assert exporter.main(["--check"]) == 0
    assert SCHEMA_FILE.read_text(encoding="utf-8") == exporter.rendered()[SCHEMA_FILE]


def test_schema_names_the_contract():
    schema = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
    assert schema["x-contract"]["name"] == "adra-context"
    assert schema["x-contract"]["version"] == "1.0.0"
    for defn in KINDS.values():
        assert defn in schema["$defs"]


def test_every_example_validates_and_loads():
    import adra.context as ctx

    files = sorted(EXAMPLES.glob("*.json"))
    assert files, "no example under docs/contracts/examples/context"
    seen = set()
    for path in files:
        prefix = next((p for p in KINDS if path.stem.startswith(p)), None)
        assert prefix is not None, f"unknown example kind: {path.name}"
        seen.add(prefix)
        document = json.loads(path.read_text(encoding="utf-8"))
        errors = list(_validator(KINDS[prefix]).iter_errors(document))
        assert not errors, f"{path.name}: {errors[0].message}"
        getattr(ctx, KINDS[prefix]).model_validate(document)
    assert seen == set(KINDS)


def test_shipped_corpus_validates_against_the_schema():
    from adra.context import ContextTask, CorpusManifest, RuleUnit

    rule_validator = _validator("RuleUnit")
    task_validator = _validator("ContextTask")
    for line in (CORPUS / "rules.jsonl").read_text(encoding="utf-8").splitlines():
        document = json.loads(line)
        assert not list(rule_validator.iter_errors(document)), document["id"]
        RuleUnit.model_validate(document)
    for line in (CORPUS / "tasks.jsonl").read_text(encoding="utf-8").splitlines():
        document = json.loads(line)
        assert not list(task_validator.iter_errors(document)), document["id"]
        ContextTask.model_validate(document)
    manifest = json.loads((CORPUS / "manifest.json").read_text(encoding="utf-8"))
    assert not list(_validator("CorpusManifest").iter_errors(manifest))
    CorpusManifest.model_validate(manifest)


def test_load_corpus_checks_hashes_and_references():
    from adra.context import DEFAULT_CORPUS_DIR, load_corpus

    corpus = load_corpus()
    assert DEFAULT_CORPUS_DIR.resolve() == CORPUS.resolve()
    assert len(corpus.rules) == corpus.manifest.counts.rules
    assert len(corpus.tasks) == corpus.manifest.counts.tasks
    by_id = corpus.rule_index()
    for task in corpus.tasks:
        assert task.applicable, task.id
        for item in task.applicable:
            assert item.rule_id in by_id, (task.id, item.rule_id)
            assert by_id[item.rule_id].created <= task.timestamp, (task.id, item.rule_id)


def test_load_corpus_refuses_a_tampered_file(tmp_path):
    from adra.context import CorpusError, load_corpus

    target = tmp_path / "corpus"
    shutil.copytree(CORPUS, target)
    rules = target / "rules.jsonl"
    lines = rules.read_text(encoding="utf-8").splitlines()
    first = json.loads(lines[0])
    first["body"] = first["body"] + " (edited)"
    lines[0] = json.dumps(first, ensure_ascii=False, sort_keys=True)
    rules.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    with pytest.raises(CorpusError, match="sha256"):
        load_corpus(target)


def test_corpus_as_of_keeps_only_rules_created_by_then():
    from adra.context import load_corpus

    corpus = load_corpus()
    cutoff = datetime(2025, 6, 1, tzinfo=UTC)
    past = corpus.rules_as_of(cutoff)
    assert past and len(past) < len(corpus.rules)
    assert all(r.created <= cutoff for r in past)
