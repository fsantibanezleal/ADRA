"""Experiment probes through a DataProvider (improvement I-21).

A probe is a :class:`ProbeSpec` (an id, one read-only statement, its purpose). It runs only
through ``DataProvider.run_sql``. A statement that is not read-only is refused before it
reaches the provider, by the same read guard every data connector applies (issue 54,
:mod:`adra.connectors.readonly`): SQL for a SQL provider (Databricks, the emulator, the CLI
connector) and KQL for Azure Monitor (:func:`adra.connectors.readonly.dialect_of`). A probe
that fails is recorded with its reason: ``ran=False``, ``reason="<kind>: <message>"`` and
``data.failure = {kind, message}``, with no ``rows`` key, so a failure can never read as zero
rows. A permission failure also carries the ``unverifiable_no_access`` finding with the
access preflight: "no access" is a conclusion only after the preflight is exhausted. A
local refusal (the read guard, or a connector built with ``allow_external=False``) is kind
``refused``: it says nothing about grants, so it carries no preflight.

:class:`ReplayData` is the DataProvider of probes that carry their own ``fixture`` (offline,
reproducible experiments).
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from adra.connectors.readonly import ExternalCallsDisabled, ReadOnlyViolation, check, dialect_of
from adra.state import ToolResult


class ProbeSpec(BaseModel):
    """One probe: an id, one read-only statement (SQL, or KQL for Azure Monitor), what it
    is for."""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,40}$")
    sql: str
    purpose: str = ""
    fixture: dict[str, Any] | None = None
    origin: str = "intake"


def refusal(sql: str, dialect: str = "sql") -> str | None:
    """Why ``sql`` is refused (not one read-only statement of ``dialect``, ``sql`` or
    ``kql``), or ``None``: the connectors' read guard
    (:func:`adra.connectors.readonly.check`)."""
    return check(sql or "", dialect)


def classify_failure(exc: BaseException) -> str:
    """``refused``, ``permission``, ``timeout``, ``cli_error`` or ``error`` for a failed
    statement. ``refused`` is a local refusal (the read guard, or ``allow_external`` false):
    nothing was sent, so it says nothing about grants."""
    if isinstance(exc, (ReadOnlyViolation, ExternalCallsDisabled)):
        return "refused"
    text = f"{type(exc).__name__}: {exc}".lower()
    if any(w in text for w in ("permission", "privilege", "not authorized", "unauthorized",
                               "access denied", "forbidden", "insufficient")):
        return "permission"
    if "timed out" in text or "timeout" in text:
        return "timeout"
    if type(exc).__name__ in ("CommandError", "CalledProcessError"):
        return "cli_error"
    return "error"


def run_probe(provider: Any, spec: ProbeSpec) -> ToolResult:
    """Run one probe through ``provider`` (see the module docstring)."""
    from adra.tools.sql_tools import PREFLIGHT

    name = str(getattr(provider, "name", type(provider).__name__))
    base = {"probe": spec.id, "sql": spec.sql, "purpose": spec.purpose, "provider": name,
            "origin": spec.origin}
    why = refusal(spec.sql, dialect_of(provider))
    if why is not None:
        return ToolResult(tool="data_probe", ran=False, reason=f"refused: {why}",
                          data={**base, "failure": {"kind": "refused", "message": why}})
    try:
        result = provider.run_sql(spec.sql)
    except Exception as exc:  # noqa: BLE001 - recorded with its reason, never as zero rows
        kind = classify_failure(exc)
        findings = []
        data = {**base, "failure": {"kind": kind, "message": str(exc)}}
        if kind == "permission":
            from adra import rubric

            data["preflight"] = PREFLIGHT
            findings.append(rubric.get("unverifiable_no_access").to_finding(
                evidence=f"probe {spec.id}: {exc}", source="data_probe"))
        return ToolResult(tool="data_probe", ran=False, reason=f"{kind}: {exc}",
                          findings=findings, data=data)
    rows = [list(r) for r in (result.get("rows") or [])]
    return ToolResult(tool="data_probe", data={
        **base, "columns": list(result.get("columns") or []), "rows": rows,
        "row_count": len(rows)})


class ReplayData:
    """A DataProvider that answers each probe from its own captured ``fixture``."""

    name = "replay"
    dialect = "sql"

    def __init__(self, fixtures: dict[str, dict[str, Any]]) -> None:
        self._fixtures = dict(fixtures)

    def run_sql(self, sql: str) -> dict:
        if sql not in self._fixtures:
            raise KeyError(f"no fixture for statement {sql!r}")
        fx = self._fixtures[sql]
        if fx.get("error"):
            raise RuntimeError(str(fx["error"]))
        return {"columns": list(fx.get("columns") or []), "rows": list(fx.get("rows") or [])}

    def health(self) -> Any:
        from adra.health import Health

        return Health(target="replay:data", status="ok", reason="probe fixtures",
                      latency_ms=0.0)


__all__ = ["ProbeSpec", "ReplayData", "classify_failure", "refusal", "run_probe"]
