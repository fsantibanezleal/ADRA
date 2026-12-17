"""Databricks Asset Bundle validation (deterministic).

"Validate with the build's own tool": run ``databricks bundle validate -t <env>``
and surface its verdict, rather than eyeballing the YAML. Read-only by default; the CLI
runs as an argv list through the command helper.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from adra.state import Severity, ToolResult, finding
from adra.tools.commands import CommandError, run_command


def bundle_validate(
    repo: Path | None,
    target: str = "dev",
    allow_external: bool = False,
    fixture: dict[str, Any] | None = None,
) -> ToolResult:
    """Run ``databricks bundle validate`` (or replay ``fixture``).

    Args:
        repo: The bundle repo root.
        target: The bundle target/environment to validate.
        allow_external: Gate; the CLI only runs when True (default dry-run).
        fixture: ``{"stdout": str, "returncode": int}`` to replay offline.

    Returns:
        A :class:`~adra.state.ToolResult`; BLOCKER unless validation returns OK.
    """
    argv = ["databricks", "bundle", "validate", "-t", target]
    timed_out, duration = False, 0.0
    if fixture is not None:
        stdout, returncode = fixture.get("stdout", ""), int(fixture.get("returncode", 0))
    elif allow_external and repo is not None:
        try:
            result = run_command(argv, cwd=repo, timeout_s=300)
        except CommandError as exc:
            return ToolResult(tool="bundle_validate", ran=False, command=argv,
                              reason=f"not run: {exc}", data={"target": target})
        stdout, returncode = result.output, result.exit_code
        timed_out, duration = result.timed_out, result.duration_ms
    else:
        return ToolResult(tool="bundle_validate", ran=False,
                          reason="external calls disabled (dry-run); pass allow_external=True",
                          data={"target": target})

    ok = returncode == 0 and "Validation OK" in stdout
    findings = []
    if not ok:
        findings.append(finding(
            Severity.BLOCKER, "bundle",
            f"`databricks bundle validate -t {target}` did not return Validation OK"
            + (" (timed out)." if timed_out else "."),
            evidence=stdout[-400:], source="bundle_validate", rubric_id="bundle_validate"))
    return ToolResult(tool="bundle_validate", findings=findings, command=argv,
                      exit_code=returncode, duration_ms=duration, timed_out=timed_out,
                      output=stdout,
                      data={"target": target, "returncode": returncode, "ok": ok})
