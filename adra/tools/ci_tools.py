"""CI command runner (deterministic).

Embodies the rule "reproduce the *exact* command the system uses, not an
approximation". The agent runs the project's real CI command and parses its result
rather than asserting the build is green.

Real mode runs the command (only when external calls are allowed) as an argv list
through :func:`adra.tools.commands.run_command`: no shell, an allowlist policy, a
timeout, and cancellation. A string command is split without a shell, so operators such
as ``&&`` or ``|`` are plain arguments. ``fixture`` mode replays a captured result so
the offline path exercises the same parsing.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from adra.state import Severity, ToolResult, finding
from adra.tools.commands import (
    CommandNotFound,
    CommandPolicy,
    CommandRefused,
    run_command,
    split_command,
)

_TESTS_RE = re.compile(r"Ran (\d+) tests?")
_NO_DATA_RE = re.compile(r"No data was collected", re.IGNORECASE)
_COVERAGE_RE = re.compile(r"TOTAL\s+\d+\s+\d+\s+(\d+)%")


def _display(command: str | Sequence[str]) -> str:
    return command if isinstance(command, str) else " ".join(str(a) for a in command)


def run_ci_command(
    command: str | Sequence[str],
    repo: Path | None = None,
    allow_external: bool = False,
    fixture: dict[str, Any] | None = None,
    *,
    policy: CommandPolicy | None = None,
    timeout_s: float | None = None,
) -> ToolResult:
    """Run ``command`` (or replay ``fixture``) and judge the test / coverage outcome.

    Args:
        command: The exact CI command to reproduce, as an argv list or a string (split
            without a shell).
        repo: Working directory for the command.
        allow_external: Gate; the command only runs when True (default dry-run).
        fixture: ``{"stdout": str, "returncode": int}`` to replay offline.
        policy: The command policy (allowlist and timeout); inside a run it defaults to
            the run's own policy.
        timeout_s: Overrides the policy timeout.

    Returns:
        A :class:`~adra.state.ToolResult`. BLOCKER on non-zero exit, a timeout, 0 tests
        collected, or coverage reporting no data. A command the policy refuses is not run
        (``ran=False`` with the reason).
    """
    shown = _display(command)
    try:
        argv: list[str] | None = split_command(command)
    except ValueError as exc:
        return ToolResult(tool="ci_command", ran=False, reason=f"invalid command: {exc}",
                          data={"command": shown})

    timed_out = False
    duration = 0.0
    if fixture is not None:
        stdout, returncode = fixture.get("stdout", ""), int(fixture.get("returncode", 0))
        replayed = True
    elif allow_external and repo is not None:
        try:
            result = run_command(argv, cwd=repo, policy=policy, timeout_s=timeout_s)
        except CommandRefused as exc:
            return ToolResult(tool="ci_command", ran=False, command=argv,
                              reason=f"refused by command policy: {exc}",
                              data={"command": shown})
        except CommandNotFound as exc:
            return ToolResult(tool="ci_command", ran=False, command=argv,
                              reason=f"not run: {exc}", data={"command": shown})
        stdout, returncode = result.output, result.exit_code
        timed_out, duration, replayed = result.timed_out, result.duration_ms, False
    else:
        return ToolResult(tool="ci_command", ran=False, command=argv,
                          reason="external calls disabled (dry-run); pass allow_external=True",
                          data={"command": shown})

    tests = int(m.group(1)) if (m := _TESTS_RE.search(stdout)) else None
    no_data = bool(_NO_DATA_RE.search(stdout))
    coverage = int(m.group(1)) if (m := _COVERAGE_RE.search(stdout)) else None

    findings = []
    if timed_out:
        findings.append(finding(Severity.BLOCKER, "ci",
                                f"CI command timed out after {duration / 1000.0:.0f}s and was "
                                "killed; not green.",
                                evidence=f"command={shown!r}", source="ci_command"))
    elif returncode != 0:
        findings.append(finding(Severity.BLOCKER, "ci",
                                f"CI command exited {returncode}; not green.",
                                evidence=f"command={shown!r}", source="ci_command"))
    if tests == 0:
        findings.append(finding(
            Severity.BLOCKER, "ci",
            "0 tests collected; coverage will report no data. Add a discoverable unit "
            "test (`test*.py`) over importable, non-notebook code.",
            evidence="Ran 0 tests", source="ci_command", rubric_id="zero_tests_no_data"))
    if no_data:
        findings.append(finding(
            Severity.BLOCKER, "coverage",
            "Coverage collected no data; the measured code is not imported by any "
            "discoverable test.", evidence="No data was collected", source="ci_command",
            rubric_id="zero_tests_no_data"))
    return ToolResult(tool="ci_command", findings=findings, command=argv,
                      exit_code=returncode, duration_ms=duration, timed_out=timed_out,
                      output=stdout,
                      data={"command": shown, "returncode": returncode, "tests": tests,
                            "coverage_pct": coverage, "no_data": no_data,
                            "replayed": replayed})
