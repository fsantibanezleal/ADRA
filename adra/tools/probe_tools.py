"""Experiment probes through a DataProvider (improvement I-21).

A probe is a :class:`ProbeSpec` (an id, one read-only SQL statement, its purpose). It runs
only through ``DataProvider.run_sql``. A statement that is not read-only is refused before
it reaches the provider. A probe that fails is recorded with its reason: ``ran=False``,
``reason="<kind>: <message>"`` and ``data.failure = {kind, message}``, with no ``rows`` key,
so a failure can never read as zero rows. A permission failure also carries the
``unverifiable_no_access`` finding with the access preflight: "no access" is a conclusion
only after the preflight is exhausted.

:class:`ReplayData` is the DataProvider of probes that carry their own ``fixture`` (offline,
reproducible experiments).
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from adra.state import ToolResult

_READ_ONLY = re.compile(r"^\s*(select|with|show|describe|desc|explain|values)\b", re.IGNORECASE)
_WRITE_WORD = re.compile(r"\b(insert|update|delete|merge|drop|alter|create|truncate|grant|"
                         r"revoke|replace|attach|detach|pragma|copy|call|exec|execute)\b",
                         re.IGNORECASE)


class ProbeSpec(BaseModel):
    """One probe: an id, one read-only SQL statement, what it is for."""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,40}$")
    sql: str
    purpose: str = ""
    fixture: dict[str, Any] | None = None
    origin: str = "intake"


def refusal(sql: str) -> str | None:
    """Why ``sql`` is refused (not one read-only statement), or ``None``."""
    body = (sql or "").strip().rstrip(";").strip()
    if not body:
        return "empty statement"
    if ";" in body:
        return "more than one statement"
    if not _READ_ONLY.match(body):
        return "not a read-only statement (SELECT, WITH, SHOW, DESCRIBE, EXPLAIN)"
    if (m := _WRITE_WORD.search(_strip_literals(body))) is not None:
        return f"write keyword {m.group(1).upper()!r} in a probe"
    return None


def _strip_literals(sql: str) -> str:
    return re.sub(r"'(?:[^']|'')*'", "''", sql)


def classify_failure(exc: BaseException) -> str:
    """``permission``, ``timeout``, ``cli_error`` or ``error`` for a failed statement."""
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
    why = refusal(spec.sql)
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
