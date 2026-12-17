"""I-26: safe command execution. Every tool command is an argv list run through one
helper that checks an allowlist policy (a setting); intake text never reaches a shell, so
shell metacharacters are refused or passed as literal arguments."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest
from _helpers import REPO_ROOT, make_settings

from adra.tools import ci_tools
from adra.tools.commands import (
    DEFAULT_ALLOWED,
    CommandPolicy,
    CommandRefused,
    run_command,
    split_command,
)


def test_split_command_keeps_windows_and_posix_paths() -> None:
    assert split_command(r'python C:\work\repo\run.py --out "C:\Program Files\x"') == [
        "python", r"C:\work\repo\run.py", "--out", r"C:\Program Files\x"]
    assert split_command('python -m coverage run -m unittest discover -s . -p "test*.py"') == [
        "python", "-m", "coverage", "run", "-m", "unittest", "discover", "-s", ".", "-p",
        "test*.py"]
    assert split_command("pytest /home/dev/repo/tests -k 'a and b'") == [
        "pytest", "/home/dev/repo/tests", "-k", "a and b"]
    assert split_command(["python", "-c", "x"]) == ["python", "-c", "x"]
    with pytest.raises(ValueError):
        split_command('python -c "unterminated')
    with pytest.raises(ValueError):
        split_command("   ")


def test_default_policy_allows_the_commands_the_skills_run() -> None:
    assert {"git", "databricks", "python", "pytest", "coverage"} <= set(DEFAULT_ALLOWED)
    policy = CommandPolicy()
    for program in ("git", "databricks", "python", "python3", "pytest", "coverage"):
        assert policy.allows(program)
    for shell in ("cmd", "powershell", "pwsh", "bash", "sh", "echo", "curl"):
        assert not policy.allows(shell)


def test_metacharacters_are_literal_arguments() -> None:
    hostile = ["a; echo INJECTED", "$(whoami)", "&&", "|", "`id`", "> out.txt", "%PATH%"]
    result = run_command([sys.executable, "-c", "import sys; print(sys.argv[1:])", *hostile])
    assert result.exit_code == 0
    assert result.output.strip() == repr(hostile)
    assert result.argv[3:] == hostile


def test_ci_command_string_never_reaches_a_shell(tmp_path) -> None:
    command = (f'"{sys.executable}" -c "import sys; print(sys.argv[1:])" '
               "&& echo INJECTED ; whoami | more")
    r = ci_tools.run_ci_command(command, repo=tmp_path, allow_external=True)
    assert r.ran and r.exit_code == 0
    assert r.output.strip() == repr(["&&", "echo", "INJECTED", ";", "whoami", "|", "more"])
    assert r.command[0] == sys.executable


def test_a_program_outside_the_allowlist_is_refused(tmp_path) -> None:
    with pytest.raises(CommandRefused, match="not in the allowlist"):
        run_command(["cmd", "/c", "echo hi"])
    r = ci_tools.run_ci_command("echo hi && del important.txt", repo=tmp_path,
                                allow_external=True)
    assert not r.ran and "refused" in r.reason and r.command == [
        "echo", "hi", "&&", "del", "important.txt"]


def test_policy_is_a_run_setting(tmp_path) -> None:
    from adra.run import run_skill

    repo = tmp_path / "repo"
    repo.mkdir()
    settings = make_settings(tmp_path, allow_external_calls=True, repo_path=repo,
                             command_policy=CommandPolicy(allowed=("git",)))
    result = run_skill("code_review", {"diff": "+++ b/a.py\n+x = 1\n",
                                       "ci_command": [sys.executable, "-c", "print(1)"]},
                       settings=settings)
    ci = result.state.grounding["ci_command"]
    assert not ci.ran and "refused" in ci.reason
    assert result.status == "escalated"


def test_a_timeout_kills_the_command() -> None:
    result = run_command([sys.executable, "-c", "import time; time.sleep(30)"], timeout_s=1)
    assert result.timed_out and result.exit_code is None and result.duration_ms < 15000


def test_ci_tool_reports_a_timeout_as_a_blocker(tmp_path) -> None:
    from adra.tools.commands import CommandPolicy as Policy

    r = ci_tools.run_ci_command([sys.executable, "-c", "import time; time.sleep(30)"],
                                repo=tmp_path, allow_external=True,
                                policy=Policy(timeout_s=1))
    assert r.ran and any("timed out" in f.message for f in r.findings)
    assert all(f.is_blocking for f in r.findings)


def test_unicode_output_is_decoded() -> None:
    code = "import sys; sys.stdout.buffer.write('caf\\u00e9 \\u4e2d'.encode('utf-8'))"
    result = run_command([sys.executable, "-c", code])
    assert result.output == "caf\u00e9 \u4e2d"


def test_no_shell_true_in_the_engine() -> None:
    pattern = re.compile(r"shell\s*=\s*True")
    offenders = [str(p.relative_to(REPO_ROOT)) for p in (REPO_ROOT / "adra").rglob("*.py")
                 if pattern.search(p.read_text(encoding="utf-8"))]
    assert offenders == []


def test_every_engine_subprocess_goes_through_the_helper() -> None:
    allowed = {Path("adra/tools/commands.py")}
    offenders = []
    for path in (REPO_ROOT / "adra").rglob("*.py"):
        rel = path.relative_to(REPO_ROOT)
        if rel in allowed:
            continue
        if re.search(r"\bsubprocess\.(run|Popen|call|check_output|check_call)\b",
                     path.read_text(encoding="utf-8")):
            offenders.append(str(rel))
    assert offenders == []
