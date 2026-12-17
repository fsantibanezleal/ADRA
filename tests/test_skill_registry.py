"""I-08: the skill registry, entry points and declarative playbooks."""

from __future__ import annotations

import tomllib
from importlib.metadata import EntryPoint

import pytest
from _helpers import PACK_EXAMPLES_DIR, REPO_ROOT, events_of, make_settings, write_pack

from adra import skills
from adra.run import run_skill
from adra.skills import (
    SKILLS,
    SkillConflict,
    discover_entry_points,
    load_playbooks,
    register_skill,
    registered,
    unregister_skill,
)
from adra.skills.base import Skill
from adra.skills.playbook import PlaybookError

BUILT_IN = {"code_review", "pr_eval", "experiment", "improve", "document", "decide"}
EXAMPLE_PACK = PACK_EXAMPLES_DIR / "example-review-pack"


class _EchoSkill(Skill):
    name = "example_echo"

    def generate(self, model, settings, state):
        return {"echo": state.intake.get("text", "")}

    def finalize(self, settings, state):
        return {"echo.md": f"echo: {state.draft.get('echo', '')}"}


def _entry_point_factory() -> Skill:
    skill = _EchoSkill()
    skill.name = "example_entry"
    return skill


def _builtin_conflict_factory() -> Skill:
    skill = _EchoSkill()
    skill.name = "code_review"
    return skill


PLAYBOOK = """\
name: {name}
version: 1.0.0
description: Example declarative review.
intake:
  type: object
  required: [diff]
  properties:
    diff: {{type: string}}
ground:
  - name: lang_scan
    tool: {tool}
    args: {{diff: $intake.diff}}
rubric: [{rubric}]
prompt: Review the diff for the selected criteria.
artifacts:
  review.md: "# {{{{skill}}}} ({{{{decision}}}})"
"""


def _playbook(name="example_playbook", tool="lang_scan_diff", rubric="language_leak") -> str:
    return PLAYBOOK.format(name=name, tool=tool, rubric=rubric)


def test_the_six_built_in_skills_keep_their_names():
    assert set(SKILLS) == BUILT_IN
    origins = registered()
    assert all(origins[name] == "built-in" for name in BUILT_IN)


def test_a_registered_skill_runs_through_the_run_api(tmp_path):
    register_skill("example_echo", _EchoSkill)
    try:
        assert registered()["example_echo"].startswith("register_skill")
        result = run_skill("example_echo", {"text": "hello"}, settings=make_settings(tmp_path))
        assert result.status == "accepted"
        assert result.artifacts["echo.md"] == "echo: hello"
    finally:
        unregister_skill("example_echo")


def test_a_duplicate_name_is_refused_with_both_origins():
    with pytest.raises(SkillConflict) as info:
        register_skill("code_review", _builtin_conflict_factory)
    assert "built-in" in str(info.value) and "register_skill" in str(info.value)


def test_an_unknown_name_lists_every_registered_name(tmp_path):
    register_skill("example_echo", _EchoSkill)
    try:
        with pytest.raises(ValueError) as info:
            run_skill("no_such_skill", {}, settings=make_settings(tmp_path))
        assert "example_echo" in str(info.value) and "code_review" in str(info.value)
    finally:
        unregister_skill("example_echo")


def test_entry_points_register_and_conflicts_name_both_origins():
    good = EntryPoint(name="example_entry", value="test_skill_registry:_entry_point_factory",
                      group="adra.skills")
    try:
        discover_entry_points([good])
        assert registered()["example_entry"] == (
            "entry point test_skill_registry:_entry_point_factory")
        bad = EntryPoint(name="code_review",
                         value="test_skill_registry:_builtin_conflict_factory",
                         group="adra.skills")
        with pytest.raises(SkillConflict) as info:
            discover_entry_points([bad])
        assert "built-in" in str(info.value) and "entry point" in str(info.value)
    finally:
        unregister_skill("example_entry")


def test_pyproject_declares_the_entry_point_group():
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "adra.skills" in data["project"]["entry-points"]


def test_load_playbooks_builds_declarative_skills(tmp_path):
    folder = tmp_path / "playbooks"
    folder.mkdir()
    (folder / "example.yaml").write_text(_playbook(), encoding="utf-8")
    built = load_playbooks(folder, register=False)
    assert [s.name for s in built] == ["example_playbook"]
    assert built[0].rubric_ids == ("language_leak",)


def test_a_playbook_from_a_directory_runs_end_to_end(tmp_path):
    folder = tmp_path / "playbooks"
    folder.mkdir()
    (folder / "example.yaml").write_text(_playbook(), encoding="utf-8")
    settings = make_settings(tmp_path, playbook_dirs=[folder])
    diff = "+++ b/src/app.py\n@@ -0,0 +1,1 @@\n+# Co-Authored-By: Claude\n"
    result = run_skill("example_playbook", {"diff": diff}, settings=settings)
    assert result.status == "escalated"
    assert result.artifacts["review.md"].startswith("# example_playbook (escalate)")
    started = events_of(result, "run.started")[0].payload
    assert started.skill_origin.startswith("playbook ")
    assert "example.yaml" in started.skill_origin


def test_a_pack_playbook_is_accepted_by_the_run_api(tmp_path):
    settings = make_settings(tmp_path, rules_packs=[EXAMPLE_PACK])
    names = [spec.name for spec, _ in settings.rules.playbooks]
    assert names
    diff = "+++ b/requirements.txt\n@@ -1,1 +1,1 @@\n-example-lib==1.0\n+example-lib==1.1\n"
    result = run_skill(names[0], {"diff": diff}, settings=settings)
    assert result.status in ("accepted", "escalated")
    assert result.artifacts


def test_a_playbook_intake_is_validated(tmp_path):
    folder = tmp_path / "playbooks"
    folder.mkdir()
    (folder / "example.yaml").write_text(_playbook(), encoding="utf-8")
    result = run_skill("example_playbook", {"no_diff": 1},
                       settings=make_settings(tmp_path, playbook_dirs=[folder]))
    assert result.status == "failed" and "diff" in result.error.message


def test_an_unknown_tool_is_refused_at_load(tmp_path):
    folder = tmp_path / "playbooks"
    folder.mkdir()
    (folder / "bad.yaml").write_text(_playbook(tool="rm_rf"), encoding="utf-8")
    with pytest.raises(PlaybookError) as info:
        load_playbooks(folder, register=False)
    assert "bad.yaml" in str(info.value) and "rm_rf" in str(info.value)
    assert "lang_scan_diff" in str(info.value)


def test_an_unknown_rubric_id_is_refused_at_load(tmp_path):
    folder = tmp_path / "playbooks"
    folder.mkdir()
    (folder / "bad.yaml").write_text(_playbook(rubric="no_such_item"), encoding="utf-8")
    with pytest.raises(PlaybookError, match="no_such_item"):
        load_playbooks(folder, register=False)


def test_a_playbook_named_like_a_built_in_is_refused(tmp_path):
    folder = tmp_path / "playbooks"
    folder.mkdir()
    (folder / "clash.yaml").write_text(_playbook(name="code_review"), encoding="utf-8")
    with pytest.raises(SkillConflict) as info:
        load_playbooks(folder)
    assert "built-in" in str(info.value) and "clash.yaml" in str(info.value)


def test_two_packs_with_one_playbook_name_are_refused(tmp_path):
    first = write_pack(tmp_path, "first_pack", {"playbooks/a.yaml": _playbook()})
    second = write_pack(tmp_path, "second_pack", {"playbooks/b.yaml": _playbook()})
    with pytest.raises(SkillConflict) as info:
        make_settings(tmp_path, rules_packs=[first, second])
    assert "first_pack" in str(info.value) and "second_pack" in str(info.value)


def test_the_registry_module_has_no_stale_playbook_state():
    assert not [name for name in registered() if name.startswith("example_")]
    assert skills.resolve_skill("code_review") is SKILLS["code_review"]
