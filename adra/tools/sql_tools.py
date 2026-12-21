"""Databricks SQL warehouse access through the ``databricks`` CLI.

:class:`DatabricksCliData` is a DataProvider (improvement I-21): ``run_sql`` runs one
statement on a SQL warehouse through the CLI as an argv list (the statement travels inside
one JSON argument, never through a shell), returns ``{"columns", "rows"}`` and raises on any
failure, so the probe runner records the reason instead of zero rows. Like every data
connector (issue 54) it applies the SQL read guard first, whatever ``allow_external`` says
(only ``allow_write=True`` passed in code lifts it), and with ``allow_external`` false it
starts no process: the refusal names the setting.

:func:`sql_probe` is the former probe tool, deprecated on 2026-12-17 in favor of
:func:`adra.tools.probe_tools.run_probe` over a DataProvider; it is kept as a thin wrapper
and refuses a statement the read guard refuses, in every mode.

Encodes the access-troubleshooting contract: never conclude "no access" without
checking profile / warehouse / grants first (the :data:`PREFLIGHT` checklist).
"""

from __future__ import annotations

import json
import warnings
from typing import Any

from adra.connectors.readonly import ExternalCallsDisabled, check_sql, guard, require_flag
from adra.state import ToolResult
from adra.tools.commands import CommandError, run_command

# The dialect DatabricksCliData's read guard applies: fixed for the class, never read from
# an instance.
_DIALECT = "sql"

PREFLIGHT = [
    "profile matches the catalog env (prod for prod_*, dev for dev_*)",
    "`databricks current-user me --profile <p>` returns the expected user",
    "warehouse_id is valid for the profile and is RUNNING",
    "the catalog exists in the workspace (SHOW CATALOGS)",
    "the schema exists (SHOW SCHEMAS IN <catalog>)",
    "the table exists (SHOW TABLES IN <catalog>.<schema>)",
    "current_user is a member of the granting security group (is_member)",
    "if the warehouse runs as a service principal, the SP has the grant",
]


class DatabricksCliData:
    """A DataProvider over the ``databricks`` CLI and one SQL warehouse.

    ``allow_external`` and ``allow_write`` must be bools (``ValueError`` otherwise);
    ``allow_write`` and ``dialect`` are read-only."""

    name = "databricks_cli"

    @property
    def dialect(self) -> str:
        """The query dialect the read guard applies (``sql``); read-only."""
        return _DIALECT

    @property
    def allow_write(self) -> bool:
        """The caller's ``allow_write`` argument, set once at construction; read-only."""
        return self._allow_write

    def __init__(self, profile: str, warehouse_id: str, *, allow_external: bool = False,
                 timeout_s: float = 120.0, allow_write: bool = False) -> None:
        self.profile = profile
        self.warehouse_id = warehouse_id
        self.allow_external = require_flag("allow_external", allow_external)
        self._allow_write = require_flag("allow_write", allow_write)
        self.timeout_s = timeout_s

    def health(self) -> Any:
        from adra.health import Health, unavailable

        if not self.allow_external:
            return unavailable("databricks_cli", str(ExternalCallsDisabled(self.name)))
        return Health(target="databricks_cli", status="ok",
                      reason=f"profile {self.profile}, warehouse {self.warehouse_id}")

    def run_sql(self, sql: str) -> dict:
        """Run one read statement; the read guard runs first, then ``allow_external``."""
        guard(sql, _DIALECT, allow_write=self._allow_write)
        if not self.allow_external:
            raise ExternalCallsDisabled(self.name)
        if not self.warehouse_id:
            raise ValueError("databricks_cli: no warehouse_id")
        payload = json.dumps({"warehouse_id": self.warehouse_id, "statement": sql,
                              "wait_timeout": "30s", "format": "JSON_ARRAY"})
        argv = ["databricks", "api", "post", "/api/2.0/sql/statements", "--profile",
                self.profile, "--json", payload]
        result = run_command(argv, timeout_s=self.timeout_s)
        if result.timed_out:
            raise TimeoutError(f"statement timed out after {self.timeout_s}s")
        if result.exit_code != 0:
            raise CommandError(f"databricks CLI exit {result.exit_code}: "
                               f"{(result.output or '')[:300]}")
        body = json.loads(result.output or "{}")
        status = (body.get("status") or {})
        if status.get("state") not in (None, "SUCCEEDED"):
            error = (status.get("error") or {}).get("message") or status.get("state")
            raise RuntimeError(f"statement {status.get('state')}: {error}")
        manifest = (body.get("manifest") or {}).get("schema") or {}
        columns = [c.get("name", "") for c in manifest.get("columns") or []]
        return {"columns": columns, "rows": (body.get("result") or {}).get("data_array") or []}


def sql_probe(
    statement: str,
    warehouse_id: str = "",
    profile: str = "dev",
    allow_external: bool = False,
    fixture: dict[str, Any] | None = None,
) -> ToolResult:
    """Deprecated 2026-12-17: use :func:`adra.tools.probe_tools.run_probe` with a
    DataProvider (:class:`DatabricksCliData`). Run a SQL statement on the warehouse, or
    replay a fixture result."""
    warnings.warn("sql_probe is deprecated since 2026-12-17; use probe_tools.run_probe with "
                  "a DataProvider", DeprecationWarning, stacklevel=2)
    return _sql_probe(statement, warehouse_id, profile, allow_external, fixture)


def _sql_probe(
    statement: str,
    warehouse_id: str = "",
    profile: str = "dev",
    allow_external: bool = False,
    fixture: dict[str, Any] | None = None,
) -> ToolResult:
    """Run a SQL statement on the warehouse, or replay a fixture result.

    Args:
        statement: The SQL to execute.
        warehouse_id: Target SQL warehouse id (required for real execution).
        profile: Databricks CLI profile (``prod`` / ``dev``).
        allow_external: Gate; the CLI only runs when True (default dry-run).
        fixture: ``{"rows": [...]}`` to replay offline.

    Returns:
        A :class:`~adra.state.ToolResult` with the returned rows in ``data["rows"]``.
        Carries no findings (a probe gathers evidence; the skill/critic interpret it). A
        statement the SQL read guard refuses is never run or replayed: ``ran=False`` with
        the reason (issue 54).
    """
    why = check_sql(statement)
    if why is not None:
        return ToolResult(tool="sql_probe", ran=False, reason=f"refused: {why}",
                          data={"statement": statement,
                                "failure": {"kind": "refused", "message": why}})
    if fixture is not None:
        rows = list(fixture.get("rows", []))
        return ToolResult(tool="sql_probe",
                          data={"statement": statement, "profile": profile, "rows": rows,
                                "row_count": len(rows)})
    if not (allow_external and warehouse_id):
        return ToolResult(tool="sql_probe", ran=False,
                          reason="external calls disabled or no warehouse_id (dry-run)",
                          data={"statement": statement, "preflight": PREFLIGHT})

    payload = json.dumps({"warehouse_id": warehouse_id, "statement": statement,
                          "wait_timeout": "30s", "format": "JSON_ARRAY"})
    argv = ["databricks", "api", "post", "/api/2.0/sql/statements", "--profile", profile,
            "--json", payload]
    try:
        result = run_command(argv, timeout_s=120)
    except CommandError as exc:
        return ToolResult(tool="sql_probe", ran=False, command=argv, reason=f"not run: {exc}",
                          data={"statement": statement, "preflight": PREFLIGHT})
    try:
        rows = json.loads(result.output or "{}").get("result", {}).get("data_array", [])
    except (json.JSONDecodeError, AttributeError):
        rows = []
    return ToolResult(tool="sql_probe", command=argv, exit_code=result.exit_code,
                      duration_ms=result.duration_ms, timed_out=result.timed_out,
                      output=result.output,
                      data={"statement": statement, "profile": profile, "rows": rows,
                            "row_count": len(rows), "preflight": PREFLIGHT})
