"""The CI skill script (``skills/adra-applied/scripts/run_ci.py``) runs its command as an
argv list without a shell, under the same program allowlist as the engine's command
helper, extendable with ``--allow-program``, and resolves the program on ``PATH`` only
(never in the working directory). Its splitter and resolver are vendored copies of
:func:`adra.tools.commands.split_command` and :func:`adra.tools.commands.resolve_program`
(the skill never imports ``adra``); this suite checks the copies against the originals."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from _helpers import REPO_ROOT, write_stub

from adra.tools.commands import (
    DEFAULT_ALLOWED,
    CommandPolicy,
    program_name,
    resolve_program,
    split_command,
)

SCRIPTS = REPO_ROOT / "skills" / "adra-applied" / "scripts"
RUN_CI = SCRIPTS / "run_ci.py"


def _load_common():
    spec = importlib.util.spec_from_file_location("adra_skill_common", SCRIPTS / "_common.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


common = _load_common()


PATHEXT = ".COM;.EXE;.BAT;.CMD"


def run_ci(*args: str, cwd: Path | None = None,
           path_prefix: Path | None = None) -> tuple[int, dict, str]:
    """Run the skill script as a user would; return (exit code, JSON result, stderr).

    ``cwd`` is the script's own working directory; ``path_prefix`` is put first on its
    ``PATH``."""
    env = None
    if path_prefix is not None:
        env = dict(os.environ)
        env["PATH"] = str(path_prefix) + os.pathsep + env.get("PATH", "")
    proc = subprocess.run([sys.executable, str(RUN_CI), *args], capture_output=True,
                          text=True, timeout=120, stdin=subprocess.DEVNULL, check=False,
                          cwd=cwd, env=env)
    return proc.returncode, json.loads(proc.stdout), proc.stderr


def same_path(a: str, b: Path | str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(str(b)))


# --- the vendored splitter equals the engine's -----------------------------------------

SPLIT_CASES = [
    "python -m pytest tests -q",
    'python -m coverage run -m unittest discover -s . -p "test*.py"',
    r'python C:\work\repo\run.py --out "C:\Program Files\x"',
    r"C:\Python313\python.exe -c pass",
    r"python C:\trailing\ ",
    "pytest /home/dev/repo/tests -k 'a and b'",
    """python -c "print('it''s')" """,
    """python -c 'print("say \\"hi\\"")'""",
    """python -c "it's" 'say "hi"'""",
    'python a"b c"d',
    'python ""',
    "python ''",
    "python -c pass && echo INJECTED",
    "python -c pass | more",
    "python -c pass ; whoami",
    "python -c pass > out.txt 2>&1",
    "python -c $(whoami) `id` %PATH%",
    "  python\t-m\npytest  ",
    "python -c \"print('\u00f1and\u00fa \u4e2d\u6587')\"",
]

SPLIT_ERRORS = [
    "",
    "   ",
    "\t\n",
    '""',
    "'' -c pass",
    'python -c "unterminated',
    "python -c 'unterminated",
    """python -c "nested 'quote" 'open""",
]


@pytest.mark.parametrize("command", SPLIT_CASES)
def test_vendored_splitter_equals_split_command(command: str) -> None:
    assert common.split_argv(command) == split_command(command)


@pytest.mark.parametrize("command", SPLIT_ERRORS)
def test_vendored_splitter_raises_where_split_command_raises(command: str) -> None:
    with pytest.raises(ValueError) as engine:
        split_command(command)
    with pytest.raises(ValueError) as vendored:
        common.split_argv(command)
    assert str(vendored.value) == str(engine.value)


def test_vendored_allowlist_and_program_name_equal_the_engine() -> None:
    assert common.ALLOWED_PROGRAMS == DEFAULT_ALLOWED
    for argv0 in ("git", "C:/x/Git.EXE", r"C:\Python313\python.exe", "/usr/bin/python3",
                  "pytest.cmd", "databricks.bat", "coverage.com", "  py  ", "tool.sh"):
        assert common.program_name(argv0) == program_name(argv0)


def test_the_skill_scripts_never_import_adra() -> None:
    for script in (SCRIPTS / "_common.py", RUN_CI):
        text = script.read_text(encoding="utf-8")
        assert "import adra" not in text and "from adra" not in text


def test_no_skill_script_runs_a_shell() -> None:
    shell_on = re.compile(r"shell\s*=\s*True")
    for script in SCRIPTS.glob("*.py"):
        assert not shell_on.search(script.read_text(encoding="utf-8")), script


# --- run_ci.py ----------------------------------------------------------------------------


def test_operators_are_plain_arguments_and_no_shell_runs(tmp_path: Path) -> None:
    sink = tmp_path / "argv.txt"
    code = f"import sys, pathlib; pathlib.Path(r'{sink}').write_text(repr(sys.argv[1:]))"
    command = f'"{sys.executable}" -c "{code}" && echo INJECTED | more > out.txt ; whoami'
    exit_code, result, stderr = run_ci("--repo", str(tmp_path), "--command", command,
                                       "--allow-external")
    assert exit_code == 0, (result, stderr)
    assert result["tool"] == "run_ci" and result["ran"] is True
    assert result["findings"] == []
    assert result["data"]["returncode"] == 0
    assert result["data"]["command"] == command
    assert result["data"]["argv"][0] == sys.executable
    assert same_path(result["data"]["program"], sys.executable)
    assert sink.read_text() == repr(
        ["&&", "echo", "INJECTED", "|", "more", ">", "out.txt", ";", "whoami"])
    assert not (tmp_path / "out.txt").exists()


def test_a_program_outside_the_allowlist_is_refused(tmp_path: Path) -> None:
    exit_code, result, stderr = run_ci("--repo", str(tmp_path), "--command",
                                       "cmd /c echo hi", "--allow-external")
    assert exit_code == 2
    assert result["ran"] is False and result["findings"] == []
    assert "'cmd'" in result["reason"] and "allowlist" in result["reason"]
    assert "--allow-program" in result["reason"]
    assert result["data"]["command"] == "cmd /c echo hi"
    assert stderr == ""


def test_allow_program_extends_the_allowlist(tmp_path: Path) -> None:
    stub = write_stub(tmp_path / "bin", "adra-stub-tool", stdout="Ran 3 tests")
    command = "adra-stub-tool --flag"
    refused_code, refused, _ = run_ci("--repo", str(tmp_path), "--command", command,
                                      "--allow-external", path_prefix=stub.parent)
    assert refused_code == 2 and refused["ran"] is False
    assert "'adra-stub-tool'" in refused["reason"]

    exit_code, result, stderr = run_ci("--repo", str(tmp_path), "--command", command,
                                       "--allow-external", "--allow-program", "git",
                                       "--allow-program", "ADRA-Stub-Tool.EXE",
                                       path_prefix=stub.parent)
    assert exit_code == 0, (result, stderr)
    assert result["ran"] is True and result["findings"] == []
    assert result["data"]["argv"] == ["adra-stub-tool", "--flag"]
    assert same_path(result["data"]["program"], stub)
    assert result["data"]["tests"] == 3


# --- program resolution: PATH only, as adra.tools.commands.resolve_program -------------------


def test_vendored_resolver_equals_the_engine(tmp_path: Path) -> None:
    stub = write_stub(tmp_path / "bin", "adra-stub-tool", stdout="x")
    planted = write_stub(tmp_path / "work", "adra-planted", stdout="x")
    search_path = os.pathsep.join(["", str(tmp_path / "empty"), str(stub.parent)])
    policy = CommandPolicy(search_path=search_path, search_pathext=PATHEXT)
    for name in ("adra-stub-tool", stub.name, str(stub), str(tmp_path / "bin" / "missing.exe"),
                 "adra-planted", "adra-no-such-program", str(planted)):
        expected = resolve_program(name, policy)
        assert common.resolve_program(name, search_path, PATHEXT) == expected, name
    assert same_path(common.resolve_program("adra-stub-tool", search_path, PATHEXT), stub)
    assert common.resolve_program("adra-planted", search_path, PATHEXT) is None


def test_a_program_planted_in_the_working_directory_is_never_run(tmp_path: Path) -> None:
    work = tmp_path / "work"
    planted = write_stub(work, "adra-planted", stdout="PLANTED")
    command = "adra-planted --x"
    # Only in the working directory (of the script and of the command): not found.
    exit_code, result, stderr = run_ci("--repo", str(work), "--command", command,
                                       "--allow-program", "adra-planted", "--allow-external",
                                       cwd=work)
    assert exit_code == 2, (result, stderr)
    assert result == {"tool": "run_ci", "ran": False, "findings": [],
                      "data": {"command": command},
                      "reason": "program 'adra-planted' not found on the search path"}

    # The same name on PATH wins; the planted copy is never picked.
    on_path = write_stub(tmp_path / "bin", "adra-planted", stdout="Ran 1 test")
    exit_code, result, _ = run_ci("--repo", str(work), "--command", command,
                                  "--allow-program", "adra-planted", "--allow-external",
                                  cwd=work, path_prefix=on_path.parent)
    assert exit_code == 0 and result["ran"] is True
    assert same_path(result["data"]["program"], on_path)
    assert not same_path(result["data"]["program"], planted)
    assert result["data"]["tests"] == 1

    # An allowlisted name planted in the working directory is not picked either.
    fake_python = write_stub(work, "python", stdout="PLANTED")
    _, result, _ = run_ci("--repo", str(work), "--command", "python -c pass",
                          "--allow-external", cwd=work)
    if result["ran"]:
        assert not same_path(result["data"]["program"], fake_python)
    else:
        assert result["reason"] == "program 'python' not found on the search path"


def test_a_full_path_is_used_as_given_and_still_checked(tmp_path: Path) -> None:
    stub = write_stub(tmp_path / "tools", "adra-stub-tool", stdout="Ran 3 tests")
    command = f'"{stub}" --flag'
    exit_code, result, _ = run_ci("--repo", str(tmp_path), "--command", command,
                                  "--allow-external")
    assert exit_code == 2 and result["ran"] is False
    assert "'adra-stub-tool' is not in the allowlist" in result["reason"]

    exit_code, result, stderr = run_ci("--repo", str(tmp_path), "--command", command,
                                       "--allow-program", "adra-stub-tool",
                                       "--allow-external")
    assert exit_code == 0, (result, stderr)
    assert result["ran"] is True and same_path(result["data"]["program"], stub)
    assert result["data"]["argv"] == [str(stub), "--flag"]
    assert result["data"]["tests"] == 3

    missing = tmp_path / "tools" / "python.exe"
    exit_code, result, _ = run_ci("--repo", str(tmp_path), "--command",
                                  f'"{missing}" -c pass', "--allow-external")
    assert exit_code == 2 and result["ran"] is False
    assert result["reason"] == f"program {str(missing)!r} not found on the search path"


def test_a_missing_program_is_not_run(tmp_path: Path) -> None:
    command = "adra-no-such-program --flag"
    exit_code, result, stderr = run_ci("--repo", str(tmp_path), "--command", command,
                                       "--allow-program", "adra-no-such-program",
                                       "--allow-external")
    assert exit_code == 2
    assert result == {"tool": "run_ci", "ran": False, "findings": [],
                      "data": {"command": command},
                      "reason": "program 'adra-no-such-program' not found on the search path"}
    assert "Traceback" not in stderr


@pytest.mark.parametrize(("command", "reason"), [
    ('python -c "print(1)', 'invalid command: unterminated " quote in command'),
    ("python -c 'print(1)", "invalid command: unterminated ' quote in command"),
    ("   ", "invalid command: empty command"),
    ("", "invalid command: empty command"),
])
def test_an_unsplittable_command_is_refused_without_a_trace(tmp_path: Path, command: str,
                                                            reason: str) -> None:
    exit_code, result, stderr = run_ci("--repo", str(tmp_path), "--command", command,
                                       "--allow-external")
    assert exit_code == 2
    assert result == {"tool": "run_ci", "ran": False, "findings": [],
                      "data": {"command": command}, "reason": reason}
    assert "Traceback" not in stderr


@pytest.mark.skipif(sys.platform != "win32", reason="cmd.exe runs batch files on Windows only")
def test_a_batch_program_with_cmd_metacharacters_is_refused(tmp_path: Path) -> None:
    # A bare name that resolves to a .cmd through PATHEXT gets the same guard.
    stub = write_stub(tmp_path / "bin", "adra-stub-tool", stdout="x")
    assert stub.suffix == ".cmd"
    exit_code, result, _ = run_ci("--repo", str(tmp_path), "--command",
                                  'adra-stub-tool "a&calc"', "--allow-program",
                                  "adra-stub-tool", "--allow-external",
                                  path_prefix=stub.parent)
    assert exit_code == 2 and result["ran"] is False
    assert "batch" in result["reason"] and "cmd.exe" in result["reason"]


def test_the_dry_run_is_unchanged() -> None:
    exit_code, result, _ = run_ci("--command", "python -m pytest && echo x")
    assert exit_code == 2
    assert result == {"tool": "run_ci", "ran": False, "findings": [],
                      "data": {"command": "python -m pytest && echo x"},
                      "reason": "dry-run: pass --allow-external to run this against a live "
                                "system"}


def test_the_fixture_replay_is_unchanged(tmp_path: Path) -> None:
    fixture = tmp_path / "ci.json"
    fixture.write_text(json.dumps({"returncode": 0,
                                   "stdout": "Ran 12 tests in 0.1s\nOK\nTOTAL 100 20 83%"}),
                       encoding="utf-8")
    exit_code, result, _ = run_ci("--command", "anything | at all", "--fixture", str(fixture))
    assert exit_code == 0
    assert result == {"tool": "run_ci", "ran": True, "findings": [],
                      "data": {"returncode": 0, "tests": 12, "coverage": 83,
                               "no_data": False, "source": "fixture"},
                      "reason": ""}

    inline = json.dumps({"returncode": 1, "stdout": "Ran 0 tests\nNo data was collected"})
    exit_code, result, _ = run_ci("--command", "x", "--fixture", inline)
    assert exit_code == 1
    assert [f["category"] for f in result["findings"]] == ["ci_failed", "zero_tests_no_data"]


@pytest.mark.parametrize(("stdout", "tests"), [
    ("..s\n3 passed, 1 skipped in 0.12s\n", 4),
    ("==== 2 failed, 5 passed, 1 xfailed, 1 warning in 1.50s ====\n", 8),
    ("143 passed, 5 skipped, 1 warning in 54.65s\n", 148),
    ("1 error in 0.30s\n", 1),
    ("==== no tests ran in 0.01s ====\n", 0),
    ("nothing that looks like a summary\n", None),
])
def test_a_pytest_summary_gives_the_test_count(tmp_path: Path, stdout: str,
                                              tests: int | None) -> None:
    fixture = tmp_path / "ci.json"
    fixture.write_text(json.dumps({"returncode": 0, "stdout": stdout}), encoding="utf-8")
    _, result, _ = run_ci("--command", "python -m pytest", "--fixture", str(fixture))
    assert result["data"]["tests"] == tests
    zero = [f for f in result["findings"] if f["category"] == "zero_tests_no_data"]
    assert bool(zero) == (tests == 0)


def test_a_real_pytest_command_reports_its_count(tmp_path: Path) -> None:
    (tmp_path / "test_one.py").write_text("def test_a():\n    assert True\n\n"
                                          "def test_b():\n    assert True\n", encoding="utf-8")
    command = (f'"{sys.executable}" -m pytest test_one.py -q -p no:cacheprovider '
               f'--basetemp "{tmp_path / "bt"}"')
    exit_code, result, stderr = run_ci("--repo", str(tmp_path), "--command", command,
                                       "--allow-external")
    assert exit_code == 0, (result, stderr)
    assert result["ran"] is True and result["findings"] == []
    assert result["data"]["returncode"] == 0 and result["data"]["tests"] == 2
