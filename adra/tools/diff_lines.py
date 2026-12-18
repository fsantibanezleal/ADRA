"""Line-level views of a unified diff, shared by the connectors (GitHub diff text), the
engineering scan and the re-review fingerprint.

Added lines are numbered in the new file: from a hunk header ``@@ -a,b +c,d @@``, or from 1
after a ``+++ b/<path>`` header when the diff carries no hunk header (the emulator's and
the tests' short diffs), the same numbering :func:`adra.tools.lang_tools.scan_diff` uses.
"""

from __future__ import annotations

import re

from adra.connectors.base import FileChange, LineChange

_HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def parse_unified(text: str) -> list[FileChange]:
    """The files of a unified diff with their added and deleted lines."""
    files: list[dict] = []
    cur: dict | None = None
    old_line = new_line = 0

    def start(path: str, old: str | None = None) -> dict:
        entry = {"path": path, "old_path": old, "change_type": "edit", "lines": []}
        files.append(entry)
        return entry

    for raw in (text or "").splitlines():
        if raw.startswith("diff --git "):
            parts = raw.split(" b/", 1)
            new_path = parts[1] if len(parts) == 2 else raw.split()[-1]
            old_path = parts[0][len("diff --git a/"):] if len(parts) == 2 else None
            cur = start(new_path, old_path if old_path != new_path else None)
            old_line = new_line = 1
            continue
        if raw.startswith("new file mode") and cur is not None:
            cur["change_type"] = "add"
            continue
        if raw.startswith("deleted file mode") and cur is not None:
            cur["change_type"] = "delete"
            continue
        if raw.startswith("rename from ") and cur is not None:
            cur["change_type"] = "rename"
            cur["old_path"] = raw[len("rename from "):]
            continue
        if raw.startswith(("rename to ", "index ", "similarity index", "old mode", "new mode")):
            continue
        if raw.startswith("--- "):
            if cur is not None and raw.strip() == "--- /dev/null":
                cur["change_type"] = "add"
            continue
        if raw.startswith("+++ "):
            target = raw[4:].strip()
            if target == "/dev/null":
                if cur is not None:
                    cur["change_type"] = "delete"
            else:
                path = target.removeprefix("b/")
                if cur is None or cur["path"] != path:
                    cur = start(path)
            old_line = new_line = 1
            continue
        if (m := _HUNK.match(raw)) is not None:
            old_line, new_line = int(m.group(1)), int(m.group(2))
            continue
        if cur is None or raw.startswith("\\"):
            continue
        if raw.startswith("+"):
            cur["lines"].append(LineChange(kind="add", new_line=new_line, text=raw[1:]))
            new_line += 1
        elif raw.startswith("-"):
            cur["lines"].append(LineChange(kind="delete", old_line=old_line, text=raw[1:]))
            old_line += 1
        else:
            old_line += 1
            new_line += 1
    return [FileChange(**f) for f in files]


def added_lines(text: str) -> list[tuple[str, int, str]]:
    """``(path, new line, text)`` of every added line of a unified diff."""
    return [(f.path, ln.new_line or 0, ln.text) for f in parse_unified(text)
            for ln in f.lines if ln.kind == "add"]


def text_at(text: str) -> dict[tuple[str, int], str]:
    """``(path, new line) -> text`` of every added line."""
    return {(p, n): t for p, n, t in added_lines(text)}


__all__ = ["added_lines", "parse_unified", "text_at"]
