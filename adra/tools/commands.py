"""Safe command execution (improvement I-26).

Every external command the engine runs goes through :func:`run_command`:

- the command is an argv list (a string is split by :func:`split_command`, which keeps
  backslashes literal so Windows paths survive); it never reaches a shell, so shell
  metacharacters in intake text are plain argument bytes;
- the program must be in the :class:`CommandPolicy` allowlist (a run setting; the default
  allows the programs the built-in skills run: git, the Databricks CLI, Python and its
  test runners) and is resolved on the policy's own search path, captured when the
  settings were built, so a run never reads ``os.environ``;
- on Windows a ``.cmd`` or ``.bat`` program (which the OS runs through ``cmd.exe``) is
  refused when an argument carries a ``cmd.exe`` metacharacter;
- stdin is closed (a command can never wait for input), a timeout always applies, and a
  cancel request of the current run, or the timeout, kills the whole process tree.
"""

from __future__ import annotations

import locale
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from adra import runtime

DEFAULT_ALLOWED: tuple[str, ...] = (
    "git", "databricks", "python", "python3", "py", "pytest", "coverage")

_WINDOWS = sys.platform == "win32"
_PROGRAM_SUFFIXES = (".exe", ".cmd", ".bat", ".com")
_BATCH_SUFFIXES = (".cmd", ".bat")
_BATCH_UNSAFE = frozenset('&|<>^%!"\r\n')
_POLL_S = 0.05


def _search_path() -> str:
    return os.environ.get("PATH", "")


def _search_pathext() -> str:
    return os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD") if _WINDOWS else ""


def program_name(argv0: str) -> str:
    """The allowlist key of a program: its base name, lower case, without a Windows
    executable suffix (``C:/x/Git.EXE`` and ``git`` both give ``git``)."""
    base = re.split(r"[\\/]", argv0.strip())[-1].lower()
    for suffix in _PROGRAM_SUFFIXES:
        if base.endswith(suffix):
            return base[: -len(suffix)]
    return base


class CommandPolicy(BaseModel):
    """Which programs a run may execute, where they are looked up, and the default
    timeout. The search path is captured from the environment when the policy is
    built (outside any run)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    allowed: tuple[str, ...] = DEFAULT_ALLOWED
    timeout_s: float = Field(default=600.0, gt=0)
    search_path: str = Field(default_factory=_search_path, repr=False)
    search_pathext: str = Field(default_factory=_search_pathext, repr=False)

    def allows(self, program: str) -> bool:
        return program_name(program) in {program_name(a) for a in self.allowed}

    def public(self) -> dict[str, object]:
        """The policy without machine-specific values (for run records)."""
        return {"allowed": list(self.allowed), "timeout_s": self.timeout_s}


class CommandError(Exception):
    """Base error of the command helper; carries the argv list."""

    def __init__(self, argv: list[str], message: str) -> None:
        super().__init__(message)
        self.argv = argv


class CommandRefused(CommandError):
    """The policy refused the command (program not allowed, unsafe batch argument)."""


class CommandNotFound(CommandError):
    """The program is allowed but is not on the policy's search path."""


class CommandResult(BaseModel):
    """The outcome of one command: argv, exit code, combined output and duration."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    argv: list[str]
    program: str
    exit_code: int | None
    output: str
    duration_ms: float = Field(ge=0)
    timed_out: bool = False


def split_command(command: str | Sequence[str]) -> list[str]:
    """Turn a command into an argv list without a shell.

    A list is used as given. A string splits on whitespace; single or double quotes
    group a token and are removed; backslashes stay literal (Windows paths). Shell
    operators such as ``&&``, ``|`` or ``;`` become ordinary arguments.
    """
    if isinstance(command, str):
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
    else:
        args = [str(a) for a in command]
    if not args or not args[0].strip():
        raise ValueError("empty command")
    return args


def resolve_program(name: str, policy: CommandPolicy) -> str | None:
    """Locate ``name`` on the policy's search path (the current directory is never
    searched). A name with a directory part is checked as given."""
    exts = [e.lower() for e in policy.search_pathext.split(os.pathsep) if e] if _WINDOWS else []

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
    for folder in policy.search_path.split(os.pathsep):
        if not folder:
            continue
        for candidate in candidates(os.path.join(folder, name)):
            if usable(candidate):
                return os.path.abspath(candidate)
    return None


def _decode(data: bytes) -> str:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode(locale.getencoding(), "replace")
    return text.replace("\r\n", "\n")


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill ``proc`` and every process it started (by its PID, never by name)."""
    if proc.poll() is not None:
        return
    if _WINDOWS:
        try:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=15, check=False,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    if proc.poll() is None:
        proc.kill()


def run_command(argv: str | Sequence[str], *, cwd: Path | str | None = None,
                policy: CommandPolicy | None = None, timeout_s: float | None = None,
                cancel: threading.Event | None = None) -> CommandResult:
    """Run one command under the policy and return its result.

    Inside a run, the policy and the cancel signal default to the run's own; a cancel
    request kills the process tree and raises :class:`adra.runtime.RunCancelled`.

    Raises:
        CommandRefused: the policy refuses the program or an argument.
        CommandNotFound: the program is not on the search path.
    """
    args = split_command(argv)
    ctx = runtime.current()
    if policy is None:
        policy = ctx.settings.command_policy if ctx is not None else CommandPolicy()
    if cancel is None and ctx is not None:
        cancel = ctx.cancel_event
    if not policy.allows(args[0]):
        raise CommandRefused(args, f"program {program_name(args[0])!r} is not in the "
                                   f"allowlist {sorted(program_name(a) for a in policy.allowed)}")
    program = resolve_program(args[0], policy)
    if program is None:
        raise CommandNotFound(args, f"program {args[0]!r} not found on the search path")
    if (_WINDOWS and program.lower().endswith(_BATCH_SUFFIXES)
            and any(_BATCH_UNSAFE & set(a) for a in args[1:])):
        raise CommandRefused(args, "a batch-file program cannot take arguments with "
                                   "cmd.exe metacharacters")
    if cancel is not None and cancel.is_set():
        raise runtime.RunCancelled(ctx.current_node if ctx else None, command=args)

    limit = timeout_s if timeout_s is not None else policy.timeout_s
    kwargs: dict[str, object] = {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE,
                                 "stderr": subprocess.STDOUT}
    if cwd is not None:
        kwargs["cwd"] = str(cwd)
    if _WINDOWS:
        kwargs["creationflags"] = (subprocess.CREATE_NO_WINDOW
                                   | subprocess.CREATE_NEW_PROCESS_GROUP)
    else:
        kwargs["start_new_session"] = True
    started = time.perf_counter()
    proc = subprocess.Popen([program, *args[1:]], **kwargs)
    chunks: list[bytes] = []
    reader = threading.Thread(target=lambda: chunks.append(proc.stdout.read()), daemon=True,
                              name=f"adra-cmd-{proc.pid}")
    reader.start()
    timed_out = cancelled = False
    while True:
        try:
            proc.wait(timeout=_POLL_S)
            break
        except subprocess.TimeoutExpired:
            pass
        if cancel is not None and cancel.is_set():
            cancelled = True
        elif time.perf_counter() - started >= limit:
            timed_out = True
        if cancelled or timed_out:
            _kill_tree(proc)
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
            break
    reader.join(timeout=5)
    duration = (time.perf_counter() - started) * 1000.0
    if cancelled:
        raise runtime.RunCancelled(ctx.current_node if ctx else None, command=args)
    return CommandResult(argv=args, program=program,
                         exit_code=None if timed_out else proc.returncode,
                         output=_decode(b"".join(chunks)), duration_ms=duration,
                         timed_out=timed_out)
