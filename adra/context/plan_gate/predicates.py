"""Matching of steps and calls against compiled rules (ADR-0015).

A compiled rule is a :class:`~adra.context.plan_gate.models.RuleCheck` in the
trigger-predicate-enforcement form: a trigger matcher, the predicate that must hold
(``unless`` for a ``forbid`` check, an earlier or later step matching ``requires`` for the
sequence checks) and the enforcement, which is always to block with a remediation.

Unknown fields (a step that leaves its repository, path, workspace or environment empty)
follow one rule, in the direction that fails closed:

- a **trigger** treats an unknown field as matching any value, so a rule still applies to
  a step that does not say where it acts (*may match*);
- an **exemption** (``unless``), a **prerequisite** and a **follow-up** must be *proven*:
  every field they restrict must be known on the step and match;
- ``same_target`` fields must be known on both steps and equal.

So an unknown target is never read as matching nothing, and never earns an exemption.

Values match as follows: ``tools`` and ``repositories`` are glob patterns
(:func:`fnmatch.fnmatchcase`), ``paths`` are path prefixes (:func:`path_covers`), action
classes, workspaces and environments are exact.

Path prefixes: backslashes count as slashes; ``.`` and empty components are normalized
away; a path with a ``..`` component never matches (it could leave the prefix); a prefix
covers itself and everything under it (``src`` covers ``src/app.py``, not ``srcx/app.py``).
When either side looks like a Windows path (a drive letter or a backslash) the comparison
ignores case, as Windows file systems do by default; otherwise case counts.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Sequence
from fnmatch import fnmatchcase
from typing import Literal, Protocol

from adra.context.plan_gate.models import RuleCheck, StepMatcher, Target

Mode = Literal["may", "proves"]
_DRIVE = re.compile(r"^[A-Za-z]:")


class Acting(Protocol):
    """What a matcher reads: a plan step or a tool call."""

    action_class: str
    tool: str
    target: Target


def _normalize(path: str) -> tuple[str, bool] | None:
    windows = bool(_DRIVE.match(path)) or "\\" in path
    text = path.replace("\\", "/")
    if ".." in text.split("/"):
        return None
    norm = posixpath.normpath(text) if text else "."
    if norm.startswith("//"):
        norm = "/" + norm.lstrip("/")
    return norm, windows


def path_covers(prefix: str | None, path: str | None) -> bool:
    """True when ``path`` is ``prefix`` or lies under it (see the module docstring)."""
    if prefix is None or path is None:
        return False
    left, right = _normalize(prefix), _normalize(path)
    if left is None or right is None:
        return False
    (p, p_win), (q, q_win) = left, right
    if p_win or q_win:
        p, q = p.casefold(), q.casefold()
    if p == ".":
        return not q.startswith("/") and not _DRIVE.match(q)
    return q == p or q.startswith(p.rstrip("/") + "/")


def _value(target: Target, field: str) -> str | None:
    value = getattr(target, field)
    return None if value in (None, "") else value


def _dimension(values: Sequence[str], actual: str | None, kind: str, mode: Mode) -> bool:
    if not values:
        return True
    if actual is None:
        return mode == "may"
    if kind == "glob":
        return any(fnmatchcase(actual, v) for v in values)
    if kind == "path":
        return any(path_covers(v, actual) for v in values)
    return actual in values


def matches(matcher: StepMatcher, item: Acting, mode: Mode) -> bool:
    """Whether ``item`` matches ``matcher`` (``may``: unknown fields match; ``proves``:
    restricted fields must be known and match)."""
    target = item.target
    return (_dimension(matcher.action_classes, item.action_class, "exact", mode)
            and _dimension(matcher.tools, item.tool, "glob", mode)
            and _dimension(matcher.repositories, _value(target, "repository"), "glob", mode)
            and _dimension(matcher.paths, _value(target, "path"), "path", mode)
            and _dimension(matcher.workspaces, _value(target, "workspace"), "exact", mode)
            and _dimension(matcher.environments, _value(target, "environment"), "exact",
                           mode))


def same_target(fields: Sequence[str], a: Acting, b: Acting) -> bool:
    """Every field in ``fields`` is known on both and equal."""
    for field in fields:
        x, y = _value(a.target, field), _value(b.target, field)
        if x is None or y is None:
            return False
        if field == "path":
            if not (path_covers(x, y) and path_covers(y, x)):
                return False
        elif x != y:
            return False
    return True


def forbid_fails(check: RuleCheck, item: Acting) -> bool:
    """A ``forbid`` check fails on ``item``: the trigger may match and the exemption is
    not proven."""
    if not matches(check.trigger, item, "may"):
        return False
    return check.unless is None or not matches(check.unless, item, "proves")


def sequence_fails(check: RuleCheck, item: Acting, others: Sequence[Acting]) -> bool:
    """A ``require_before`` or ``require_after`` check fails on ``item``: the trigger may
    match and no step of ``others`` (the earlier or the later ones) proves the requirement
    on the same target."""
    if not matches(check.trigger, item, "may"):
        return False
    if check.requires is None:
        raise ValueError(f"a {check.kind} check needs a 'requires' matcher")
    return not any(matches(check.requires, other, "proves")
                   and same_target(check.same_target, item, other) for other in others)


def describe(item: Acting) -> str:
    """``<class> with <tool> on <target>`` for messages."""
    known = item.target.known()
    where = ", ".join(f"{k} {v}" for k, v in known.items()) if known else "an unknown target"
    return f"{item.action_class} with {item.tool} on {where}"


__all__ = ["describe", "forbid_fails", "matches", "path_covers", "same_target",
           "sequence_fails"]
