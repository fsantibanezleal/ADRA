"""Revision tools (deterministic, I-15): the removed-keys resolver and the deletion scan.

- :func:`removed_keys` grounds ``over_deletion_regression``: every declared key (a
  catalog or configuration entry) present in the old revision and absent from the new
  one is a BLOCKER at ``path:line`` of the old revision, unless the intake declares that
  exact key as an intended removal (``intended_change.removed_keys``: ``"path:key"``),
  which keeps it in the record as a MINOR finding. Keys are read from whole revisions
  (``before`` / ``after`` maps of path to text) or from the old and new sides of a diff.
  A key removed and added again (a move) is not removed; a key under a removed parent is
  reported once, as its parent.
- :func:`deletion_scan` grounds ``destructive_deletions`` for ``code_review``: deleted
  files, dropped or truncated tables (added SQL lines), and removed public functions or
  classes that the diff does not define again, each with its location.
"""

from __future__ import annotations

import dataclasses
import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

from adra import rubric
from adra.state import Finding, Severity, ToolResult

_KEY_FILES = (".yml", ".yaml", ".json", ".toml", ".ini", ".cfg", ".properties", ".env",
              ".conf")
_SECTION = re.compile(r"^\[\[?([^\]]+)\]\]?$")
_KEY = re.compile(r"""^["']?([A-Za-z0-9_][A-Za-z0-9_.\-/]*)["']?\s*(?::(?!:)|=(?!=))""")
_HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
_DROP = re.compile(r"\b(DROP\s+(TABLE|VIEW|SCHEMA|DATABASE)|TRUNCATE(?:\s+TABLE)?)\b",
                   re.IGNORECASE)
_DEF = re.compile(r"^\s*(?:export\s+)?(?:async\s+)?(def|class|function)\s+([A-Za-z]\w*)")


def _line_keys(lines: Iterable[tuple[int, str]]) -> dict[str, int]:
    """Key paths of a YAML-, JSON-, TOML- or INI-like text: ``{dotted.path: line}``."""
    keys: dict[str, int] = {}
    stack: list[tuple[int, str]] = []
    section: str | None = None
    for lineno, text in lines:
        stripped = text.strip()
        if not stripped or stripped.startswith(("#", ";", "//", "- ", "{", "}", "[", "]"))\
                and not _SECTION.match(stripped):
            continue
        if match := _SECTION.match(stripped):
            section = match.group(1).strip()
            stack = []
            keys.setdefault(section, lineno)
            continue
        match = _KEY.match(stripped)
        if not match:
            continue
        indent = len(text) - len(text.lstrip(" "))
        while stack and stack[-1][0] >= indent:
            stack.pop()
        parts = ([section] if section else []) + [k for _, k in stack] + [match.group(1)]
        keys.setdefault(".".join(parts), lineno)
        stack.append((indent, match.group(1)))
    return keys


def _json_keys(text: str) -> set[str] | None:
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None
    out: set[str] = set()

    def walk(node: Any, prefix: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                path = f"{prefix}.{key}" if prefix else str(key)
                out.add(path)
                walk(value, path)

    walk(data, "")
    return out


def _keys_of(path: str, text: str) -> dict[str, int]:
    keys = _line_keys(enumerate(text.splitlines(), start=1))
    if path.lower().endswith(".json") and (exact := _json_keys(text)) is not None:
        keys = {k: keys.get(k, 1) for k in exact}
    return keys


def _top(removed: dict[str, int]) -> dict[str, int]:
    """Drop keys whose parent key is removed too (reported once, as the parent)."""
    return {k: v for k, v in removed.items()
            if not any(k.startswith(parent + ".") for parent in removed if parent != k)}


def _diff_sides(diff: str) -> dict[str, tuple[list[tuple[int, str]], list[tuple[int, str]]]]:
    """Per file of a diff: the old side (context and removed lines, old numbering) and the
    new side (context and added lines, new numbering)."""
    files: dict[str, tuple[list[tuple[int, str]], list[tuple[int, str]]]] = {}
    path: str | None = None
    old = new = 0
    for raw in (diff or "").splitlines():
        if raw.startswith("--- a/"):
            path = raw[6:].strip()
            continue
        if raw.startswith("+++ b/"):
            path = raw[6:].strip()
            old = new = 1
            continue
        if raw.startswith(("+++ /dev/null", "--- /dev/null", "diff --git", "index ")):
            continue
        if match := _HUNK.match(raw):
            old, new = int(match.group(1)), int(match.group(2))
            continue
        if path is None or raw.startswith("\\"):
            continue
        sides = files.setdefault(path, ([], []))
        if raw.startswith("-"):
            sides[0].append((old, raw[1:]))
            old += 1
        elif raw.startswith("+"):
            sides[1].append((new, raw[1:]))
            new += 1
        else:
            text = raw.removeprefix(" ")
            sides[0].append((old, text))
            sides[1].append((new, text))
            old += 1
            new += 1
    return files


def removed_keys(before: Mapping[str, str] | None = None, after: Mapping[str, str] | None = None,
                 diff: str = "", allowed: Iterable[str] = ()) -> ToolResult:
    """Resolve every key removed across two revisions (or the two sides of ``diff``)."""
    declared = {str(a) for a in allowed}
    removed: list[tuple[str, str, int]] = []
    unsupported: list[str] = []
    checked: list[str] = []
    if before:
        for path, old_text in sorted(before.items()):
            if after is None or path not in after:
                continue
            if not path.lower().endswith(_KEY_FILES):
                unsupported.append(path)
                continue
            checked.append(path)
            old_keys, new_keys = _keys_of(path, old_text), _keys_of(path, after[path])
            gone = _top({k: v for k, v in old_keys.items() if k not in new_keys})
            removed.extend((path, k, line) for k, line in gone.items())
    elif diff:
        for path, (old_side, new_side) in sorted(_diff_sides(diff).items()):
            if not path.lower().endswith(_KEY_FILES):
                unsupported.append(path)
                continue
            checked.append(path)
            old_keys, new_keys = _line_keys(old_side), _line_keys(new_side)
            gone = _top({k: v for k, v in old_keys.items() if k not in new_keys})
            removed.extend((path, k, line) for k, line in gone.items())
    item = rubric.get("over_deletion_regression")
    findings: list[Finding] = []
    for path, key, line in sorted(removed, key=lambda r: (r[0], r[2])):
        ref = f"{path}:{key}"
        if ref in declared:
            f = item.to_finding(evidence=f"removed key {key!r} of {path} is declared in "
                                         "intended_change.removed_keys",
                                source="removed_keys", location=f"{path}:{line}")
            findings.append(dataclasses.replace(f, severity=Severity.MINOR))
        else:
            findings.append(item.to_finding(
                evidence=f"removed key {key!r} of {path} (line {line} of the old revision) "
                         "is not declared as intended", source="removed_keys",
                location=f"{path}:{line}"))
    return ToolResult(tool="removed_keys", findings=findings, data={
        "removed": [f"{p}:{k}" for p, k, _ in sorted(removed, key=lambda r: (r[0], r[2]))],
        "declared": sorted(declared), "checked": checked, "unsupported": unsupported})


def deletion_scan(diff: str) -> ToolResult:
    """Deleted files, dropped tables and removed public functions of a unified diff."""
    item = rubric.get("destructive_deletions")
    deleted: list[str] = []
    dropped: list[tuple[str, str]] = []
    removed_defs: dict[str, list[tuple[str, int, str]]] = {}
    added_defs: dict[str, set[str]] = {}
    old_path: str | None = None
    new_path: str | None = None
    git_deleted: str | None = None
    old = new = 0
    for raw in (diff or "").splitlines():
        if raw.startswith("diff --git"):
            parts = raw.split()
            git_deleted = parts[2][2:] if len(parts) >= 3 and parts[2].startswith("a/") else None
            continue
        if raw.startswith("deleted file mode") and git_deleted:
            if git_deleted not in deleted:
                deleted.append(git_deleted)
            continue
        if raw.startswith("--- a/"):
            old_path = raw[6:].strip()
            continue
        if raw.startswith("--- /dev/null"):
            old_path = None
            continue
        if raw.startswith("+++ /dev/null"):
            new_path = None
            if old_path and old_path not in deleted:
                deleted.append(old_path)
            continue
        if raw.startswith("+++ b/"):
            new_path = raw[6:].strip()
            old = new = 1
            continue
        if match := _HUNK.match(raw):
            old, new = int(match.group(1)), int(match.group(2))
            continue
        if raw.startswith("+"):
            text = raw[1:]
            if new_path and (m := _DROP.search(text)):
                kind = m.group(2).lower() if m.group(2) else "table"
                label = f"dropped {kind}" if m.group(2) else "truncated table"
                dropped.append((f"{new_path}:{new}", f"{label}: {text.strip()}"))
            if new_path and (d := _DEF.match(text)):
                added_defs.setdefault(new_path, set()).add(d.group(2))
            new += 1
        elif raw.startswith("-"):
            text = raw[1:]
            path = old_path
            if path and path not in deleted and (d := _DEF.match(text)) \
                    and not d.group(2).startswith("_"):
                kind = "class" if d.group(1) == "class" else "function"
                removed_defs.setdefault(path, []).append((d.group(2), old, kind))
            old += 1
        elif not raw.startswith("\\"):
            old += 1
            new += 1
    findings: list[Finding] = []
    for path in deleted:
        findings.append(item.to_finding(evidence=f"deleted file: {path}", source="deletion_scan",
                                        location=path))
    for location, evidence in dropped:
        findings.append(item.to_finding(evidence=evidence, source="deletion_scan",
                                        location=location))
    removed_public: list[str] = []
    for path, defs in sorted(removed_defs.items()):
        if path in deleted:
            continue
        for name, line, kind in defs:
            if name in added_defs.get(path, set()):
                continue
            removed_public.append(f"{path}:{name}")
            findings.append(item.to_finding(evidence=f"removed public {kind}: {name}",
                                            source="deletion_scan",
                                            location=f"{path}:{line}"))
    return ToolResult(tool="deletion_scan", findings=findings, data={
        "deleted_files": deleted, "dropped": [e for _, e in dropped],
        "removed_public": removed_public})
