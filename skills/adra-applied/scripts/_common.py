"""Shared helpers for the ADRA Applied deterministic tools.

Every tool script prints a single JSON object shaped like the engine's ToolResult
(tool, ran, findings, data, reason) and exits non-zero when a blocking finding is
present. Tools are read-only / dry-run unless ``--allow-external`` is passed, and
accept ``--fixture`` to replay a captured result offline (no network, no secrets).

Standard library only, so the scripts are portable with no install step.

External commands are argv lists, never shell strings. ``split_argv``, ``program_name``,
``resolve_program`` and ``ALLOWED_PROGRAMS`` are vendored copies of ``split_command``,
``program_name``, ``resolve_program`` and ``DEFAULT_ALLOWED`` in the engine's command
helper (``adra/tools/commands.py``), so a command string is read, checked and resolved
the same way with or without the ``adra`` package installed;
``tests/test_skill_run_ci.py`` checks the copies against the originals.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

BLOCKER = "BLOCKER"
MAJOR = "MAJOR"
MINOR = "MINOR"
NIT = "NIT"

_BLOCKING = {BLOCKER, MAJOR}

# The programs a skill script may run by default: the engine's ``DEFAULT_ALLOWED``.
ALLOWED_PROGRAMS: tuple[str, ...] = (
    "git", "databricks", "python", "python3", "py", "pytest", "coverage")

_WINDOWS = sys.platform == "win32"
_PROGRAM_SUFFIXES = (".exe", ".cmd", ".bat", ".com")
BATCH_SUFFIXES = (".cmd", ".bat")
# Characters cmd.exe interprets; a batch-file program (which Windows runs through
# cmd.exe) never takes an argument that carries one.
BATCH_UNSAFE = frozenset('&|<>^%!"\r\n')


def split_argv(command: str) -> list[str]:
    """Turn a command string into an argv list without a shell.

    Splits on whitespace; single or double quotes group a token and are removed;
    backslashes stay literal (Windows paths). Shell operators such as ``&&``, ``|``,
    ``;`` or ``>`` become ordinary arguments.

    Raises:
        ValueError: an unterminated quote, or an empty command.
    """
    args: list[str] = []
    current: list[str] = []
    quote: str | None = None
    in_token = False
    for ch in command:
        if quote is not None:
            if ch == quote:
                quote = None
            else:
                current.append(ch)
        elif ch in "\"'":
            quote = ch
            in_token = True
        elif ch.isspace():
            if in_token:
                args.append("".join(current))
                current, in_token = [], False
        else:
            current.append(ch)
            in_token = True
    if quote is not None:
        raise ValueError(f"unterminated {quote} quote in command")
    if in_token:
        args.append("".join(current))
    if not args or not args[0].strip():
        raise ValueError("empty command")
    return args


def program_name(argv0: str) -> str:
    """The allowlist key of a program: its base name, lower case, without a Windows
    executable suffix (``C:/x/Git.EXE`` and ``git`` both give ``git``)."""
    base = re.split(r"[\\/]", argv0.strip())[-1].lower()
    for suffix in _PROGRAM_SUFFIXES:
        if base.endswith(suffix):
            return base[: -len(suffix)]
    return base


def resolve_program(name: str, search_path: str | None = None,
                    search_pathext: str | None = None) -> str | None:
    """Locate ``name`` on the search path (``PATH`` by default); the working directory
    is never searched. A name with a directory part is checked as given. On Windows a
    name without a ``PATHEXT`` suffix is tried with each suffix (``PATHEXT`` by default).
    Returns the absolute path, or None when the program is not found."""
    if search_path is None:
        search_path = os.environ.get("PATH", "")
    if search_pathext is None:
        search_pathext = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD") if _WINDOWS else ""
    exts = [e.lower() for e in search_pathext.split(os.pathsep) if e] if _WINDOWS else []

    def candidates(base: str) -> list[str]:
        if not _WINDOWS:
            return [base]
        if Path(base).suffix.lower() in exts:
            return [base]
        return [base + ext for ext in exts]

    def usable(path: str) -> bool:
        return os.path.isfile(path) and (_WINDOWS or os.access(path, os.X_OK))

    if re.search(r"[\\/]", name):
        return next((os.path.abspath(c) for c in candidates(name) if usable(c)), None)
    for folder in search_path.split(os.pathsep):
        if not folder:
            continue
        for candidate in candidates(os.path.join(folder, name)):
            if usable(candidate):
                return os.path.abspath(candidate)
    return None


def finding(severity: str, category: str, message: str, **extra: Any) -> dict:
    """Build a typed finding. ``severity`` is one of BLOCKER/MAJOR/MINOR/NIT."""
    item = {"severity": severity, "category": category, "message": message}
    item.update({k: v for k, v in extra.items() if v not in (None, "", [])})
    return item


def is_blocking(f: dict) -> bool:
    return f.get("severity") in _BLOCKING


def result(tool: str, ran: bool = True, findings: list | None = None,
           data: dict | None = None, reason: str = "") -> dict:
    return {
        "tool": tool,
        "ran": ran,
        "findings": findings or [],
        "data": data or {},
        "reason": reason,
    }


def run_cmd(args, cwd: str | None = None, timeout: int = 120,
            shell: bool = False) -> dict:
    """Run a command, capturing stdout+stderr and the return code.

    Pass ``args`` as an argv list (see :func:`split_argv`); ``shell`` is kept for the
    signature, and no skill script sets it. Never raises on a non-zero exit; the caller
    inspects ``returncode``. Returns a
    dict {cmd, returncode, stdout, stderr}. On a missing executable or timeout the
    returncode is set to a sentinel and the error goes to ``stderr``.
    """
    try:
        proc = subprocess.run(
            args, cwd=cwd, capture_output=True, text=True,
            timeout=timeout, shell=shell, check=False,
        )
        return {
            "cmd": args if isinstance(args, str) else " ".join(args),
            "returncode": proc.returncode,
            "stdout": proc.stdout or "",
            "stderr": proc.stderr or "",
        }
    except FileNotFoundError as exc:
        return {"cmd": args, "returncode": 127, "stdout": "", "stderr": str(exc)}
    except subprocess.TimeoutExpired as exc:
        return {"cmd": args, "returncode": 124, "stdout": "", "stderr": f"timeout: {exc}"}


def load_fixture(value: str | None) -> Any:
    """Load a fixture: a path to a JSON file, or an inline JSON string, or None."""
    if not value:
        return None
    if os.path.exists(value):
        with open(value, "r", encoding="utf-8") as fh:
            return json.load(fh)
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        return None


def emit(res: dict) -> int:
    """Print the result as JSON and return the process exit code.

    Exit 0 when clean, 1 when any finding is blocking, 2 when the tool could not
    run (ran is False and a reason was given but no findings).
    """
    print(json.dumps(res, ensure_ascii=True, indent=2))
    if any(is_blocking(f) for f in res.get("findings", [])):
        return 1
    if not res.get("ran", True) and not res.get("findings"):
        return 2
    return 0


def dry_run_note(allow_external: bool) -> str:
    return "" if allow_external else (
        "dry-run: pass --allow-external to run this against a live system"
    )
