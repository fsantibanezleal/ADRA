"""run_ci.py · reproduce the EXACT CI command (ADR-0001/0004).

Runs the repository's exact CI command (never an approximation) and parses the
test count (unittest "Ran N tests" or the pytest summary line), the "no data
collected" signal, and the coverage percentage.

No shell, ever. The command string is split into an argv list the way the engine's
command helper splits it (``adra/tools/commands.py``): whitespace separates
arguments, single or double quotes group one and are removed, backslashes stay
literal (Windows paths), and shell operators such as ``&&``, ``|``, ``;`` or ``>``
are plain arguments handed to the program. A CI pipeline step written as a shell
sequence (``a && b``) is reproduced as one ``run_ci.py`` call per command.

The program (the first argument) must be in the allowlist: git, databricks, python,
python3, py, pytest, coverage (the engine's default). ``--allow-program <name>``
(repeatable) adds a program for this call. A bare program name is resolved on
``PATH`` only, never in the working directory, with ``PATHEXT`` suffixes on Windows,
exactly as the engine's ``resolve_program``; a path given in the command is used as
given (and still checked against the allowlist by its base name). The result's
``data.program`` is the resolved path. On Windows a ``.bat`` or ``.cmd`` program is
refused when an argument carries a cmd.exe metacharacter, since Windows runs a batch
file through cmd.exe. A refused, unsplittable or not-found command is not run: the
result has ``ran`` false and the reason (exit code 2, as the dry run).

Usage:
    python run_ci.py --repo <path> --command "<exact CI command>" --allow-external
    python run_ci.py --repo <path> --command "make test" --allow-program make --allow-external
    python run_ci.py --command "..." --fixture fixture.json          # offline replay

Fixture shape: {"returncode": 0, "stdout": "Ran 12 tests ... TOTAL 100 20 83%"}

Blocking (BLOCKER): non-zero exit, zero tests ("Ran 0 tests", "no tests ran"),
or "No data was collected".
"""

from __future__ import annotations

import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common as c

_RAN = re.compile(r"Ran\s+(\d+)\s+tests?", re.IGNORECASE)
_NODATA = re.compile(r"No data was collected", re.IGNORECASE)
_COV = re.compile(r"TOTAL\s+\d+\s+\d+\s+(\d+)%")
# The pytest summary line: "3 passed, 1 skipped, 1 warning in 0.12s", optionally framed
# by "=" and followed by "(0:01:02)"; or "no tests ran in 0.01s".
_PYTEST_SUMMARY = re.compile(
    r"^[=\s]*((?:\d+ [a-z]+(?:, )?)+) in [\d.]+s(?: \([^)]*\))?[=\s]*$", re.MULTILINE)
_PYTEST_NONE = re.compile(r"^[=\s]*no tests ran in [\d.]+s", re.MULTILINE)
_PYTEST_COUNT = re.compile(r"(\d+) (passed|failed|skipped|xfailed|xpassed|errors?)\b")


def _test_count(output: str) -> int | None:
    """Tests run: unittest's "Ran N tests", else the last pytest summary line (every
    outcome counted, as unittest counts failures, errors and skips)."""
    if m := _RAN.search(output):
        return int(m.group(1))
    summaries = list(_PYTEST_SUMMARY.finditer(output))
    if summaries:
        return sum(int(n) for n, _ in _PYTEST_COUNT.findall(summaries[-1].group(1)))
    if _PYTEST_NONE.search(output):
        return 0
    return None


def analyze(returncode: int, output: str, min_coverage: int | None) -> tuple[list, dict]:
    findings: list = []
    tests = _test_count(output)
    no_data = bool(_NODATA.search(output))
    cov = int(_COV.search(output).group(1)) if _COV.search(output) else None
    data = {"returncode": returncode, "tests": tests, "coverage": cov, "no_data": no_data}

    if returncode not in (0, None):
        findings.append(c.finding(
            c.BLOCKER, "ci_failed", f"CI command exited non-zero ({returncode})",
            source="run_ci"))
    if tests == 0 or no_data:
        findings.append(c.finding(
            c.BLOCKER, "zero_tests_no_data",
            "no tests were collected ('Ran 0 tests' / 'No data was collected')",
            evidence=f"tests={tests} no_data={no_data}", source="run_ci"))
    if min_coverage is not None and cov is not None and cov < min_coverage:
        findings.append(c.finding(
            c.MAJOR, "coverage_below_gate",
            f"coverage {cov}% is below the gate of {min_coverage}%", source="run_ci"))
    return findings, data


def check_command(command: str,
                  extra_programs: list[str]) -> tuple[list[str] | None, str | None, str]:
    """Split ``command`` without a shell, check it against the allowlist and resolve the
    program on ``PATH`` (never in the working directory).

    Returns ``(argv, program, "")`` when it may run, else ``(None, None, reason)``.
    """
    try:
        argv = c.split_argv(command)
    except ValueError as exc:
        return None, None, f"invalid command: {exc}"
    allowed = {c.program_name(p) for p in (*c.ALLOWED_PROGRAMS, *extra_programs)}
    name = c.program_name(argv[0])
    if name not in allowed:
        return None, None, (f"program {name!r} is not in the allowlist {sorted(allowed)}; "
                            f"pass --allow-program {name} to allow it")
    program = c.resolve_program(argv[0])
    if program is None:
        return None, None, f"program {argv[0]!r} not found on the search path"
    if (sys.platform == "win32" and program.lower().endswith(c.BATCH_SUFFIXES)
            and any(c.BATCH_UNSAFE & set(a) for a in argv[1:])):
        return None, None, ("a batch-file program cannot take arguments with cmd.exe "
                            "metacharacters (Windows runs it through cmd.exe)")
    return argv, program, ""


def main() -> int:
    ap = argparse.ArgumentParser(description="Reproduce the exact CI command (no shell).")
    ap.add_argument("--repo")
    ap.add_argument("--command", required=True,
                    help="the exact CI command string (split into argv, never run by a shell)")
    ap.add_argument("--min-coverage", type=int, default=None)
    ap.add_argument("--allow-external", action="store_true")
    ap.add_argument("--allow-program", action="append", default=[], metavar="NAME",
                    help="add a program to the allowlist for this call (repeatable)")
    ap.add_argument("--fixture")
    args = ap.parse_args()

    fx = c.load_fixture(args.fixture)
    if fx is not None:
        findings, data = analyze(int(fx.get("returncode", 0)),
                                 fx.get("stdout", ""), args.min_coverage)
        data["source"] = "fixture"
        return c.emit(c.result("run_ci", True, findings, data))

    if not args.allow_external:
        return c.emit(c.result(
            "run_ci", False, reason=c.dry_run_note(False),
            data={"command": args.command}))

    argv, program, refusal = check_command(args.command, args.allow_program)
    if argv is None or program is None:
        return c.emit(c.result("run_ci", False, reason=refusal,
                               data={"command": args.command}))

    run = c.run_cmd([program, *argv[1:]], cwd=args.repo, timeout=900)
    output = (run["stdout"] or "") + (run["stderr"] or "")
    findings, data = analyze(run["returncode"], output, args.min_coverage)
    data["command"] = args.command
    data["argv"] = argv
    data["program"] = program
    return c.emit(c.result("run_ci", True, findings, data))


if __name__ == "__main__":
    raise SystemExit(main())
