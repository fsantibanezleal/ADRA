"""Deterministic data checks over a DataProvider (improvement I-23): the grounding tools of
the ``data_validation``, ``production_health`` and ``cost_review`` skills, and registry
entries a playbook can use.

Every check builds one read-only SQL statement from validated identifiers (a table or column
name must be a plain, optionally dotted, identifier; numbers are numbers), runs it only
through ``DataProvider.run_sql``, and returns a :class:`~adra.state.ToolResult` whose
``data`` names the provider. A statement that fails is recorded with its reason
(``ran=False``, ``data.failure``), never as an empty result.
"""

from __future__ import annotations

import re
import statistics
from datetime import UTC, datetime
from typing import Any

from adra.state import Finding, ToolResult

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*){0,2}$")


def ident(name: Any, what: str = "identifier") -> str:
    """``name`` when it is a plain identifier (``a``, ``s.t``, ``c.s.t``); else ValueError."""
    value = str(name or "")
    if not _IDENT.match(value):
        raise ValueError(f"{what} {value!r} is not a plain identifier")
    return value


def _number(value: Any, what: str) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{what} {value!r} is not a number") from None


def _finding(rid: str, message: str, location: str, evidence: str) -> Finding:
    from adra import rubric

    item = rubric.get(rid)
    return Finding(severity=item.severity, category=item.category, message=message,
                   location=location, evidence=evidence, source="data_tools", rubric_id=rid,
                   impact=item.impact)


def _run(provider: Any, tool: str, sql: str, **data: Any) -> tuple[ToolResult | None, dict]:
    """Run ``sql``; ``(None, result)`` on success, ``(failed ToolResult, {})`` otherwise."""
    from adra.tools.probe_tools import classify_failure

    name = str(getattr(provider, "name", type(provider).__name__))
    try:
        return None, provider.run_sql(sql)
    except Exception as exc:  # noqa: BLE001 - recorded with its reason, never as zero rows
        kind = classify_failure(exc)
        return ToolResult(tool=tool, ran=False, reason=f"{kind}: {exc}",
                          data={"provider": name, "sql": sql, **data,
                                "failure": {"kind": kind, "message": str(exc)}}), {}


def _base(provider: Any, sql: str, **data: Any) -> dict[str, Any]:
    return {"provider": str(getattr(provider, "name", type(provider).__name__)), "sql": sql,
            **data}


def row_count(provider: Any, table: str, min_rows: Any = 1, **_: Any) -> ToolResult:
    t = ident(table, "table")
    minimum = _number(min_rows, "min_rows") or 0
    sql = f"SELECT COUNT(*) AS n FROM {t}"
    failed, res = _run(provider, "data_row_count", sql, table=t)
    if failed:
        return failed
    n = int(res["rows"][0][0]) if res.get("rows") else 0
    findings = [] if n >= minimum else [_finding(
        "data_check_failed", f"{t} has {n} rows, below the minimum {minimum:g}", t, sql)]
    return ToolResult(tool="data_row_count", findings=findings,
                      data=_base(provider, sql, table=t, rows=n, min_rows=minimum))


def null_check(provider: Any, table: str, column: str, **_: Any) -> ToolResult:
    t, c = ident(table, "table"), ident(column, "column")
    sql = f"SELECT COUNT(*) AS nulls FROM {t} WHERE {c} IS NULL"
    failed, res = _run(provider, "data_null_check", sql, table=t, column=c)
    if failed:
        return failed
    n = int(res["rows"][0][0]) if res.get("rows") else 0
    findings = [] if n == 0 else [_finding(
        "data_check_failed", f"{t}.{c} has {n} null value(s)", f"{t}.{c}", sql)]
    return ToolResult(tool="data_null_check", findings=findings,
                      data=_base(provider, sql, table=t, column=c, nulls=n))


def unique_check(provider: Any, table: str, column: str, **_: Any) -> ToolResult:
    t, c = ident(table, "table"), ident(column, "column")
    sql = (f"SELECT {c}, COUNT(*) AS n FROM {t} WHERE {c} IS NOT NULL GROUP BY {c} "
           f"HAVING COUNT(*) > 1")
    failed, res = _run(provider, "data_unique_check", sql, table=t, column=c)
    if failed:
        return failed
    dupes = res.get("rows") or []
    findings = [] if not dupes else [_finding(
        "data_check_failed", f"{t}.{c} has {len(dupes)} duplicated value(s)", f"{t}.{c}",
        f"first: {dupes[:3]}")]
    return ToolResult(tool="data_unique_check", findings=findings,
                      data=_base(provider, sql, table=t, column=c, duplicated=len(dupes)))


def range_check(provider: Any, table: str, column: str, **kw: Any) -> ToolResult:
    t, c = ident(table, "table"), ident(column, "column")
    lo, hi = _number(kw.get("min"), "min"), _number(kw.get("max"), "max")
    conds = ([f"{c} < {lo!r}"] if lo is not None else []) + \
            ([f"{c} > {hi!r}"] if hi is not None else [])
    if not conds:
        raise ValueError("range_check needs min, max or both")
    sql = f"SELECT COUNT(*) AS outside FROM {t} WHERE {' OR '.join(conds)}"
    failed, res = _run(provider, "data_range_check", sql, table=t, column=c)
    if failed:
        return failed
    n = int(res["rows"][0][0]) if res.get("rows") else 0
    findings = [] if n == 0 else [_finding(
        "data_check_failed", f"{t}.{c} has {n} value(s) outside [{lo}, {hi}]", f"{t}.{c}",
        sql)]
    return ToolResult(tool="data_range_check", findings=findings,
                      data=_base(provider, sql, table=t, column=c, outside=n, min=lo, max=hi))


def freshness(provider: Any, table: str, column: str, max_age_hours: Any = 24,
              now: Any = None, **_: Any) -> ToolResult:
    t, c = ident(table, "table"), ident(column, "column")
    limit = _number(max_age_hours, "max_age_hours") or 24.0
    sql = f"SELECT MAX({c}) AS newest FROM {t}"
    failed, res = _run(provider, "data_freshness", sql, table=t, column=c)
    if failed:
        return failed
    newest = res["rows"][0][0] if res.get("rows") else None
    reference = datetime.fromisoformat(str(now)) if now \
        else datetime.now(UTC)
    findings: list[Finding] = []
    age = None
    if newest is None:
        findings.append(_finding("data_check_failed", f"{t}.{c} has no value", f"{t}.{c}", sql))
    else:
        stamp = datetime.fromisoformat(str(newest))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=UTC)
        age = (reference - stamp).total_seconds() / 3600.0
        if age > limit:
            findings.append(_finding("data_check_failed",
                                     f"{t}.{c} is {age:.1f} h old, over {limit:g} h",
                                     f"{t}.{c}", f"newest {newest}"))
    return ToolResult(tool="data_freshness", findings=findings,
                      data=_base(provider, sql, table=t, column=c, newest=newest,
                                 age_hours=None if age is None else round(age, 2)))


def job_runs_health(provider: Any, table: str = "job_runs", job: str | None = None,
                    max_failure_rate: Any = 0.0, duration_factor: Any = 2.0,
                    **_: Any) -> ToolResult:
    """Per job: failed runs above ``max_failure_rate`` and runs slower than
    ``duration_factor`` times the job's median duration. The table has the columns
    ``job_name, run_id, status, started_at, duration_s``."""
    t = ident(table, "table")
    rate = _number(max_failure_rate, "max_failure_rate") or 0.0
    factor = _number(duration_factor, "duration_factor") or 2.0
    where = f" WHERE job_name = '{ident(job, 'job')}'" if job else ""
    sql = (f"SELECT job_name, run_id, status, duration_s FROM {t}{where} "
           "ORDER BY job_name, run_id")
    failed, res = _run(provider, "job_runs_health", sql, table=t)
    if failed:
        return failed
    by_job: dict[str, list[list[Any]]] = {}
    for row in res.get("rows") or []:
        by_job.setdefault(str(row[0]), []).append(row)
    findings: list[Finding] = []
    summary = {}
    for name, rows in sorted(by_job.items()):
        fails = [r[1] for r in rows if str(r[2]).upper() not in ("SUCCESS", "SUCCEEDED", "OK")]
        ok = [float(r[3]) for r in rows if r[1] not in fails and r[3] is not None]
        median = statistics.median(ok) if ok else None
        slow = [r[1] for r in rows if median and r[3] is not None and float(r[3]) > factor * median]
        summary[name] = {"runs": len(rows), "failed": fails, "slow": slow, "median_s": median}
        if len(fails) / len(rows) > rate:
            findings.append(_finding("job_run_failures",
                                     f"{name}: {len(fails)} of {len(rows)} run(s) failed",
                                     name, f"failed run ids {fails}"))
        if slow:
            findings.append(_finding("job_run_failures",
                                     f"{name}: {len(slow)} run(s) over {factor:g}x the median "
                                     f"duration ({median:g} s)", name, f"slow run ids {slow}"))
    return ToolResult(tool="job_runs_health", findings=findings,
                      data=_base(provider, sql, table=t, jobs=summary))


def cost_by_resource(provider: Any, table: str = "cost_daily", threshold: Any = 1.5,
                     window_days: Any = 7, **_: Any) -> ToolResult:
    """Per resource: the latest day's cost against the median of the previous
    ``window_days`` days; above ``threshold`` times the median is a finding. The table has
    the columns ``day, resource, cost``."""
    t = ident(table, "table")
    limit = _number(threshold, "threshold")
    window = int(_number(window_days, "window_days") or 7)
    sql = f"SELECT resource, day, cost FROM {t} ORDER BY resource, day"
    failed, res = _run(provider, "cost_by_resource", sql, table=t)
    if failed:
        return failed
    by_resource: dict[str, list[list[Any]]] = {}
    for row in res.get("rows") or []:
        by_resource.setdefault(str(row[0]), []).append(row)
    findings: list[Finding] = []
    summary = {}
    for name, rows in sorted(by_resource.items()):
        latest = rows[-1]
        previous = [float(r[2]) for r in rows[:-1][-window:]]
        median = statistics.median(previous) if previous else None
        summary[name] = {"latest_day": latest[1], "latest": float(latest[2]), "median": median}
        if median and limit is not None and float(latest[2]) > limit * median:
            findings.append(_finding(
                "cost_threshold_exceeded",
                f"{name}: {float(latest[2]):g} on {latest[1]} is over {limit:g}x the median "
                f"{median:g} of the previous {len(previous)} day(s)", name,
                f"days {[r[1] for r in rows]}"))
    return ToolResult(tool="cost_by_resource", findings=findings,
                      data=_base(provider, sql, table=t, resources=summary))


__all__ = ["cost_by_resource", "freshness", "ident", "job_runs_health", "null_check",
           "range_check", "row_count", "unique_check"]
