"""The tool registry: the deterministic tools a declarative playbook may ground on.

A playbook names a tool by id and passes it arguments, literal values or ``$intake.<field>``
references into the run's intake. Every tool here is one of the engine's own deterministic
tools; a playbook can only select and parametrize them, never add code. Tools that touch a
repository or run a command take the run's settings (repository path, the external-calls
switch and the command policy), never a value from the playbook.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from adra.state import ToolResult
from adra.tools import (
    bundle_tools,
    ci_tools,
    discovery_tools,
    git_tools,
    lang_tools,
    revision_tools,
)

ToolFn = Callable[[dict[str, Any], Any], ToolResult]


@dataclass(frozen=True)
class ToolSpec:
    """One registered tool: its id, the arguments it takes, and how it is called."""

    name: str
    args: tuple[str, ...]
    required: tuple[str, ...]
    description: str
    call: ToolFn


def _lang_scan(a: dict[str, Any], settings: Any) -> ToolResult:
    return lang_tools.scan_language(str(a.get("text", "")), kind=str(a.get("kind", "doc")))


def _lang_scan_diff(a: dict[str, Any], settings: Any) -> ToolResult:
    return lang_tools.scan_diff(str(a.get("diff", "")))


def _test_discovery(a: dict[str, Any], settings: Any) -> ToolResult:
    return discovery_tools.check_test_discovery(
        discovery_tools.added_paths(str(a.get("diff", ""))),
        pattern=str(a.get("pattern", "test*.py")))


def _ci_command(a: dict[str, Any], settings: Any) -> ToolResult:
    return ci_tools.run_ci_command(a["command"], repo=settings.repo_path,
                                   allow_external=settings.allow_external_calls,
                                   fixture=a.get("fixture"), policy=settings.command_policy)


def _merge_base(a: dict[str, Any], settings: Any) -> ToolResult:
    return git_tools.merge_base_health(settings.repo_path, source=str(a.get("source", "HEAD")),
                                       target=str(a.get("target", "develop")),
                                       fixture=a.get("fixture"))


def _bundle(a: dict[str, Any], settings: Any) -> ToolResult:
    return bundle_tools.bundle_validate(settings.repo_path, target=str(a.get("target", "dev")),
                                        allow_external=settings.allow_external_calls,
                                        fixture=a.get("fixture"))


def _deletion_scan(a: dict[str, Any], settings: Any) -> ToolResult:
    return revision_tools.deletion_scan(str(a.get("diff", "")))


def _removed_keys(a: dict[str, Any], settings: Any) -> ToolResult:
    return revision_tools.removed_keys(before=a.get("before"), after=a.get("after"),
                                       diff=str(a.get("diff", "") or ""),
                                       allowed=list(a.get("allowed") or []))


def _engineering_scan(a: dict[str, Any], settings: Any) -> ToolResult:
    from adra.tools.engineering_tools import engineering_scan

    return engineering_scan(str(a.get("diff", "") or ""), ci_duration_s=a.get("ci_duration_s"),
                            ci_timeout_s=a.get("ci_timeout_s"),
                            min_margin=float(a.get("min_margin") or 0.2))


def _data(fn_name: str) -> ToolFn:
    """A registry entry over :mod:`adra.tools.data_tools`: it reads the run's
    DataProvider (``settings.data_provider``), never a value from the playbook."""

    def call(a: dict[str, Any], settings: Any) -> ToolResult:
        from adra.connectors import data_provider_of
        from adra.connectors.base import DataProviderMissing
        from adra.tools import data_tools

        provider = data_provider_of(settings)
        if provider is None:
            raise DataProviderMissing(f"tool {fn_name} reads data: configure "
                                      "Settings.data_provider (CLI --data)")
        return getattr(data_tools, fn_name)(provider, **a)
    return call


#: Tools that read the run's DataProvider (a playbook using one needs it configured).
DATA_TOOLS = frozenset({"data_row_count", "data_null_check", "data_unique_check",
                        "data_range_check", "data_freshness", "job_runs_health",
                        "cost_by_resource"})


TOOLS: dict[str, ToolSpec] = {spec.name: spec for spec in (
    ToolSpec("lang_scan", ("text", "kind"), ("text",),
             "language and AI-session-leak scan of one text", _lang_scan),
    ToolSpec("lang_scan_diff", ("diff",), ("diff",),
             "language and leak scan of the added lines of a diff", _lang_scan_diff),
    ToolSpec("test_discovery", ("diff", "pattern"), ("diff",),
             "test files the CI discovery pattern never collects", _test_discovery),
    ToolSpec("ci_command", ("command", "fixture"), ("command",),
             "reproduce the exact CI command", _ci_command),
    ToolSpec("merge_base_health", ("source", "target", "fixture"), (),
             "stale base, deletions and resource renames", _merge_base),
    ToolSpec("bundle_validate", ("target", "fixture"), (),
             "validate a bundle with its own tool", _bundle),
    ToolSpec("deletion_scan", ("diff",), ("diff",),
             "deleted files, dropped tables and removed public functions", _deletion_scan),
    ToolSpec("removed_keys", ("before", "after", "diff", "allowed"), (),
             "declared keys removed across revisions", _removed_keys),
    ToolSpec("engineering_scan", ("diff", "ci_duration_s", "ci_timeout_s", "min_margin"),
             ("diff",), "deterministic engineering and model checks on added lines",
             _engineering_scan),
    ToolSpec("data_row_count", ("table", "min_rows"), ("table",),
             "row count of a table against a minimum (DataProvider)", _data("row_count")),
    ToolSpec("data_null_check", ("table", "column"), ("table", "column"),
             "null values in a column (DataProvider)", _data("null_check")),
    ToolSpec("data_unique_check", ("table", "column"), ("table", "column"),
             "duplicate values in a column (DataProvider)", _data("unique_check")),
    ToolSpec("data_range_check", ("table", "column", "min", "max"), ("table", "column"),
             "values of a column outside [min, max] (DataProvider)", _data("range_check")),
    ToolSpec("data_freshness", ("table", "column", "max_age_hours", "now"),
             ("table", "column"), "age of the newest timestamp (DataProvider)",
             _data("freshness")),
    ToolSpec("job_runs_health", ("table", "job", "max_failure_rate", "duration_factor"),
             (), "failed and slow runs per job (DataProvider)", _data("job_runs_health")),
    ToolSpec("cost_by_resource", ("table", "threshold", "window_days"), (),
             "latest daily cost per resource against its recent median (DataProvider)",
             _data("cost_by_resource")),
)}


def resolve_args(args: dict[str, Any], intake: dict[str, Any]) -> dict[str, Any]:
    """Replace ``$intake.<field>[.<field>...]`` references with the intake's values (a
    missing field resolves to ``None``)."""
    out: dict[str, Any] = {}
    for key, value in args.items():
        if isinstance(value, str) and value.startswith("$intake."):
            node: Any = intake
            for part in value[len("$intake."):].split("."):
                node = node.get(part) if isinstance(node, dict) else None
            out[key] = node
        else:
            out[key] = value
    return out
