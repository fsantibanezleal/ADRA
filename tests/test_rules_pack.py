"""I-09: rules packs (schema, loader, merge, provenance, wiring, refusals)."""

from __future__ import annotations

import json

import jsonschema
import pytest
from _helpers import PACK_EXAMPLES_DIR, PACK_SCHEMA_PATH, events_of, make_settings, write_pack

from adra import rubric
from adra.config import load_settings
from adra.rules_pack import (
    PACK_CONTRACT_NAME,
    PACK_CONTRACT_VERSION,
    PackError,
    load_pack,
    load_packs,
    pack_schema,
    read_pack_document,
)
from adra.run import run_skill
from adra.state import Severity

EXAMPLES = sorted(p for p in PACK_EXAMPLES_DIR.iterdir() if p.is_dir())

OVERRIDE = """\
items:
  - id: swallowed_error
    severity: blocker
    method: Every broad except must re-raise or log with the exception.
"""


def test_the_schema_file_is_current_and_names_the_contract():
    on_disk = json.loads(PACK_SCHEMA_PATH.read_text(encoding="utf-8"))
    assert on_disk == pack_schema()
    assert on_disk["x-contract"] == {"name": PACK_CONTRACT_NAME,
                                     "version": PACK_CONTRACT_VERSION,
                                     "owner": "adra/rules_pack.py"}
    assert (PACK_CONTRACT_NAME, PACK_CONTRACT_VERSION) == ("adra-rules-pack", "1.0.0")


@pytest.mark.parametrize("pack_dir", EXAMPLES, ids=[p.name for p in EXAMPLES])
def test_every_example_pack_validates_and_loads(pack_dir):
    schema = json.loads(PACK_SCHEMA_PATH.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(schema).validate(read_pack_document(pack_dir))
    pack = load_pack(pack_dir)
    assert pack.manifest.name and pack.manifest.version


def test_examples_cover_every_layout_part():
    parts = set()
    for pack_dir in EXAMPLES:
        doc = read_pack_document(pack_dir)
        parts |= {key for key, value in doc.items() if value}
    assert parts >= {"manifest", "rubric", "prompts", "standards", "language", "filters",
                     "playbooks"}


def test_an_override_changes_the_item_and_records_its_origin(tmp_path):
    pack = write_pack(tmp_path, "team_rules", {"rubric/override.yaml": OVERRIDE})
    rules = load_packs([pack])
    item = rules.get("swallowed_error")
    assert item.severity is Severity.BLOCKER
    assert item.title == rubric.get("swallowed_error").title  # untouched fields stay
    origin = rules.origins["swallowed_error"]
    assert (origin.pack, origin.file) == ("team_rules", "rubric/override.yaml")
    assert rules.origins["stale_merge_base"].pack == "built-in"


def test_disabled_true_removes_a_built_in(tmp_path):
    pack = write_pack(tmp_path, "team_rules", {
        "rubric/off.yaml": "items:\n  - id: minimum_functional\n    disabled: true\n"})
    rules = load_packs([pack])
    assert "minimum_functional" not in [it.id for it in rules.for_skill("code_review")]
    assert rules.disabled["minimum_functional"].pack == "team_rules"


def test_the_later_pack_wins_by_id(tmp_path):
    first = write_pack(tmp_path, "first", {"rubric/a.yaml": OVERRIDE})
    second = write_pack(tmp_path, "second", {
        "rubric/b.yaml": "items:\n  - id: swallowed_error\n    severity: minor\n"})
    rules = load_packs([first, second])
    assert rules.get("swallowed_error").severity is Severity.MINOR
    assert rules.origins["swallowed_error"].pack == "second"


def test_a_new_semantic_item_is_added_and_a_new_deterministic_one_refused(tmp_path):
    new = """\
items:
  - id: example_new_item
    title: Example new criterion
    severity: major
    category: example
    kind: semantic
    applies_to: [code_review]
    method: Check the example property.
    impact: The example property breaks.
    incident: Example incident.
"""
    rules = load_packs([write_pack(tmp_path, "adds", {"rubric/new.yaml": new})])
    assert "example_new_item" in [it.id for it in rules.for_skill("code_review")]
    bad = write_pack(tmp_path, "adds_det", {
        "rubric/new.yaml": new.replace("kind: semantic", "kind: deterministic")})
    with pytest.raises(PackError, match="deterministic"):
        load_packs([bad])
    kind_change = write_pack(tmp_path, "kind_change", {
        "rubric/k.yaml": "items:\n  - id: swallowed_error\n    kind: deterministic\n"})
    with pytest.raises(PackError, match="kind"):
        load_packs([kind_change])


def test_an_invalid_pack_names_its_file_and_first_error_and_no_run_starts(tmp_path):
    bad = write_pack(tmp_path, "broken", {
        "rubric/bad.yaml": "items:\n  - id: swallowed_error\n    severity: catastrophic\n"})
    with pytest.raises(PackError) as info:
        make_settings(tmp_path, rules_packs=[bad])
    message = str(info.value)
    assert "rubric/bad.yaml" in message.replace("\\", "/") and "severity" in message
    assert not (tmp_path / "runs").exists()


def test_a_nonexistent_pack_path_is_refused(tmp_path):
    with pytest.raises(PackError, match="does not exist"):
        make_settings(tmp_path, rules_packs=[tmp_path / "missing"])
    with pytest.raises(PackError, match="pack.yaml"):
        load_packs([write_pack(tmp_path, "no_manifest", manifest=False)])


def test_a_pack_never_runs_code(tmp_path):
    tagged = write_pack(tmp_path, "tagged", {
        "filters.yaml": "rules: !!python/object/apply:os.system [\"echo hacked\"]\n"})
    with pytest.raises(PackError):
        load_packs([tagged])
    script = write_pack(tmp_path, "script", {"hooks/install.py": "print('x')\n"})
    with pytest.raises(PackError, match="layout"):
        load_packs([script])


def test_a_pack_never_holds_a_secret_and_never_expands_variables(tmp_path):
    secret = write_pack(tmp_path, "secret", {
        "prompts/critic.md": "Use key sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789\n"})
    with pytest.raises(PackError, match="secret"):
        load_packs([secret])
    literal = write_pack(tmp_path, "literal", {"filters.yaml": """\
rules:
  - id: keep_literal
    match: {rubric_ids: [minimum_functional]}
    action: downgrade
    to: nit
    reason: "${ANTHROPIC_API_KEY} stays literal"
"""})
    rules = load_packs([literal])
    assert rules.filters[0][0].reason == "${ANTHROPIC_API_KEY} stays literal"


def test_packs_are_read_at_settings_build_never_during_a_run(tmp_path, monkeypatch):
    pack = write_pack(tmp_path, "team_rules", {"rubric/override.yaml": OVERRIDE})
    settings = make_settings(tmp_path, rules_packs=[pack])
    (pack / "rubric" / "override.yaml").write_text(
        "items:\n  - id: swallowed_error\n    severity: nit\n", encoding="utf-8")

    def refuse(*_a, **_k):
        raise AssertionError("packs must not be read during a run")

    monkeypatch.setattr("adra.rules_pack.load_packs", refuse)
    monkeypatch.setattr("adra.rules_pack.load_pack", refuse)
    result = run_skill("code_review", {"diff": "+++ b/src/app.py\n+x = 1\n"}, settings=settings)
    assert result.status == "escalated"
    rules = events_of(result, "run.started")[0].payload.rules
    entry = next(i for i in rules["items"] if i["id"] == "swallowed_error")
    assert entry["origin"] == "team_rules" and entry["severity"] == "blocker"


def test_the_record_lists_each_pack_item_with_its_provenance(tmp_path):
    pack = PACK_EXAMPLES_DIR / "example-review-pack"
    result = run_skill("code_review", {"diff": "+++ b/src/app.py\n+x = 1\n"},
                       settings=make_settings(tmp_path, rules_packs=[pack]))
    rules = events_of(result, "run.started")[0].payload.rules
    assert [p["name"] for p in rules["packs"]] == [load_pack(pack).manifest.name]
    kinds = {i["kind"] for i in rules["items"] if i["origin"] != "built-in"}
    assert kinds >= {"rubric", "prompt", "standard", "language", "filter", "playbook"}
    assert all(":" not in i.get("file", "") for i in rules["items"])  # no machine path


def test_a_pack_prompt_and_standard_reach_the_critic(tmp_path):
    pack = write_pack(tmp_path, "team_rules", {
        "prompts/critic.md": "EXAMPLE-CRITIC-ROLE: attack every claim.\n",
        "standards/review.md": "EXAMPLE-STANDARD: every change names its rollback.\n"})
    result = run_skill("code_review", {"diff": "+++ b/src/app.py\n+x = 1\n"},
                       settings=make_settings(tmp_path, rules_packs=[pack]))
    calls = [ev.payload for ev in events_of(result, "model.call") if ev.payload.node == "critic"]
    assert calls and "EXAMPLE-CRITIC-ROLE" in calls[0].system.text
    assert "EXAMPLE-STANDARD" in calls[0].system.text


def test_a_rubric_override_reaches_the_critic_prompt_and_findings(tmp_path):
    pack = write_pack(tmp_path, "team_rules", {"rubric/override.yaml": OVERRIDE})
    result = run_skill("code_review", {"diff": "+++ b/src/app.py\n+x = 1\n"},
                       settings=make_settings(tmp_path, rules_packs=[pack]))
    calls = [ev.payload for ev in events_of(result, "model.call") if ev.payload.node == "critic"]
    assert "Every broad except must re-raise" in calls[0].system.text
    assert "[MUST-BLOCK] `swallowed_error`" in calls[0].system.text


def test_client_dir_is_one_more_pack_path_read_once(tmp_path):
    client = write_pack(tmp_path, "client_rules", {"rubric/override.yaml": OVERRIDE})
    extra = write_pack(tmp_path, "extra_rules")
    settings = load_settings(environ={"ADRA_CLIENT_DIR": str(client)}, dotenv=None,
                             runs_dir=tmp_path / "runs", rules_packs=[extra])
    assert [p.name for p in settings.rules_packs] == ["client_rules", "extra_rules"]
    assert settings.client_dir == client
    assert settings.rules.origins["swallowed_error"].pack == "client_rules"


def test_a_client_dir_without_a_manifest_stays_a_standards_suite(tmp_path):
    suite = tmp_path / "suite"
    suite.mkdir()
    (suite / "conventions.md").write_text("# Conventions\n", encoding="utf-8")
    settings = load_settings(environ={"ADRA_CLIENT_DIR": str(suite)}, dotenv=None)
    assert settings.client_dir == suite and settings.rules_packs == []
