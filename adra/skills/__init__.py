"""Skill registry (improvement I-08).

The six built-in skills keep their names (``SKILLS``). The three skeleton skills over a
DataProvider (``data_validation``, ``production_health``, ``cost_review``; origin
``built-in skeleton``) are registered at import. More skills come from three sources, and
every name is unique across all of them:

- :func:`register_skill` (a factory or an instance, registered by code);
- the ``adra.skills`` entry-point group of installed distributions, discovered once,
  lazily (:func:`discover_entry_points`);
- declarative playbooks: per run, from the run's rules packs (``playbooks/*.yaml``) and
  playbook directories (``Settings.playbook_dirs``), read when the settings are built; or
  process-wide with :func:`load_playbooks`.

A duplicate name is refused with both origins (:class:`SkillConflict`); an unknown name is
refused with the list of registered names. :func:`resolve_skill` is what the run API and
the critic use.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from adra.rules_pack import PlaybookError, SkillConflict, read_playbook_dir
from adra.skills.base import Skill
from adra.skills.code_review import CodeReviewSkill
from adra.skills.decide import DecideSkill
from adra.skills.document import DocumentSkill
from adra.skills.experiment import ExperimentSkill
from adra.skills.improve import ImproveSkill
from adra.skills.playbook import PlaybookSkill
from adra.skills.pr_eval import PrEvalSkill
from adra.skills.skeletons import SKELETON_ORIGIN, SKELETONS

ENTRY_POINT_GROUP = "adra.skills"
BUILT_IN = "built-in"

SKILLS: dict[str, Skill] = {
    s.name: s
    for s in (
        CodeReviewSkill(),
        PrEvalSkill(),
        ExperimentSkill(),
        ImproveSkill(),
        DocumentSkill(),
        DecideSkill(),
    )
}

_ORIGINS: dict[str, str] = dict.fromkeys(SKILLS, BUILT_IN)
_EXTRA: dict[str, Skill] = {}
_LOCK = threading.RLock()
_DISCOVERED = False
_PLAYBOOK_CACHE: dict[tuple[int, str], PlaybookSkill] = {}

# The skeleton skills over a DataProvider (I-23) are registered skills, not built-ins:
# SKILLS keeps the six names; a pack specializes a skeleton with a playbook of its own name.
for _cls in SKELETONS:
    _EXTRA[_cls.name] = _cls()
    _ORIGINS[_cls.name] = SKELETON_ORIGIN
del _cls


def _origin_of(factory: Any) -> str:
    module = getattr(factory, "__module__", None) or type(factory).__module__
    name = getattr(factory, "__qualname__", None) or type(factory).__qualname__
    return f"register_skill {module}.{name}"


def register_skill(name: str, factory: Callable[[], Skill] | Skill, *,
                   origin: str | None = None) -> Skill:
    """Register a skill under ``name`` (a factory called once, or an instance).

    Raises:
        SkillConflict: the name is taken; the message names both origins.
    """
    origin = origin or _origin_of(factory)
    with _LOCK:
        if name in _ORIGINS:
            raise SkillConflict(f"skill {name!r} is defined twice: {_ORIGINS[name]} and "
                                f"{origin}")
        skill = factory if isinstance(factory, Skill) else factory()
        if not isinstance(skill, Skill):
            raise TypeError(f"skill factory for {name!r} returned {type(skill).__name__}, "
                            "not a Skill")
        skill.name = name
        _EXTRA[name] = skill
        _ORIGINS[name] = origin
    return skill


def unregister_skill(name: str) -> None:
    """Remove a registered (non built-in) skill; a no-op for an unknown name."""
    if name in SKILLS:
        raise ValueError(f"built-in skill {name!r} cannot be unregistered")
    with _LOCK:
        _EXTRA.pop(name, None)
        _ORIGINS.pop(name, None)


def discover_entry_points(eps: Iterable[Any] | None = None) -> None:
    """Register the skills of the ``adra.skills`` entry-point group (installed
    distributions, once), or of the given entry points."""
    global _DISCOVERED
    if eps is None:
        with _LOCK:
            if _DISCOVERED:
                return
            _DISCOVERED = True
        from importlib.metadata import entry_points

        eps = entry_points(group=ENTRY_POINT_GROUP)
    for ep in eps:
        origin = f"entry point {ep.value}"
        with _LOCK:
            if ep.name in _ORIGINS:
                raise SkillConflict(f"skill {ep.name!r} is defined twice: "
                                    f"{_ORIGINS[ep.name]} and {origin}")
        register_skill(ep.name, ep.load(), origin=origin)


def registered() -> dict[str, str]:
    """Every process-wide skill name and its origin."""
    discover_entry_points()
    with _LOCK:
        return dict(sorted(_ORIGINS.items()))


def load_playbooks(directory: Path | str, register: bool = True) -> list[PlaybookSkill]:
    """Build the playbook skills of ``directory/*.yaml`` (refused at load on an unknown
    tool, rubric id or template field) and, when ``register``, register them
    process-wide."""
    from adra import rubric

    folder = Path(directory)
    known = {it.id for it in rubric.RUBRIC}
    built: list[PlaybookSkill] = []
    for spec, origin in read_playbook_dir(folder, known):
        skill = PlaybookSkill(spec, origin=f"playbook {origin}")
        if register:
            register_skill(spec.name, skill, origin=skill.origin)
        built.append(skill)
    return built


def _run_rules(settings: Any | None) -> Any:
    if settings is None:
        from adra import runtime

        ctx = runtime.current()
        settings = ctx.settings if ctx is not None else None
    return getattr(settings, "rules", None) if settings is not None else None


def _run_playbook(rules: Any, name: str) -> PlaybookSkill | None:
    for spec, origin in getattr(rules, "playbooks", ()) or ():
        if spec.name == name:
            key = (id(spec), name)
            if key not in _PLAYBOOK_CACHE:
                _PLAYBOOK_CACHE[key] = PlaybookSkill(spec, origin=f"playbook {origin}")
            return _PLAYBOOK_CACHE[key]
    return None


def check_run_playbooks(settings: Any) -> None:
    """Refuse a run whose pack or directory playbooks reuse a registered name."""
    names = registered()
    for spec, origin in getattr(_run_rules(settings), "playbooks", ()) or ():
        if spec.name in names:
            raise SkillConflict(f"skill {spec.name!r} is defined twice: {names[spec.name]} "
                                f"and playbook {origin}")


def available(settings: Any | None = None) -> list[str]:
    """Every name a run with ``settings`` accepts."""
    names = set(registered())
    names |= {spec.name for spec, _ in getattr(_run_rules(settings), "playbooks", ()) or ()}
    return sorted(names)


def resolve_skill(name: str, settings: Any | None = None) -> Skill:
    """The skill for ``name``: built-in, registered, or a playbook of the run's rules
    (``settings``, or the current run's)."""
    discover_entry_points()
    if name in SKILLS:
        return SKILLS[name]
    with _LOCK:
        if name in _EXTRA:
            return _EXTRA[name]
    skill = _run_playbook(_run_rules(settings), name)
    if skill is not None:
        return skill
    raise ValueError(f"unknown skill {name!r}; registered: {available(settings)}")


def skill_origin(name: str, settings: Any | None = None) -> str:
    """Where the skill ``name`` comes from (built-in, a registration, a playbook)."""
    names = registered()
    if name in names:
        return names[name]
    skill = _run_playbook(_run_rules(settings), name)
    return skill.origin if skill is not None else "unknown"


__all__ = [
    "SKILLS",
    "PlaybookError",
    "PlaybookSkill",
    "SkillConflict",
    "available",
    "check_run_playbooks",
    "discover_entry_points",
    "load_playbooks",
    "register_skill",
    "registered",
    "resolve_skill",
    "skill_origin",
    "unregister_skill",
]
