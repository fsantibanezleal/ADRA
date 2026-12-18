"""The engineering scan (improvement I-24): the deterministic engineering and model checks
over the ADDED lines of a diff. Each check is the grounding tool of one rubric item; the
semantic items of the same wave (job dependencies, idempotent write keys, the read grant of
a new source, leakage, the champion gate, drift monitoring) are judged by the critic.

Checks (rubric id: what fires):

- ``schema_change_by_alter``: an ``ALTER TABLE`` statement (a schema change belongs in the
  declared schema plus the job's schema evolution, not an in-place ALTER).
- ``timezone_naive_datetime``: ``datetime.now()`` without a timezone, ``datetime.utcnow()``
  or ``datetime.utcfromtimestamp()`` (naive timestamps).
- ``schedule_change``: a cron or schedule expression added or changed (the cadence change
  must be confirmed against its consumers).
- ``personal_notification_recipient``: a literal e-mail address in a notification block
  (a personal mailbox instead of a group or a variable).
- ``ignored_path_committed``: a path that ignore rules must exclude (``.env``,
  ``__pycache__``, ``*.pyc``, ``.venv``, ``*.log``) is part of the diff.
- ``ci_time_margin``: the CI duration leaves less than ``min_margin`` (default 20 %) of the
  CI time limit (both given in the intake: ``ci_duration_s``, ``ci_timeout_s``).
- ``temporal_split``: ``train_test_split(`` without ``shuffle=False`` (a random split of
  time-ordered data leaks the future into training).
- ``reproducibility_seed``: a random split or a randomized estimator without
  ``random_state``.
"""

from __future__ import annotations

import re
from typing import Any

from adra.state import Finding, ToolResult
from adra.tools.diff_lines import parse_unified

_ALTER = re.compile(r"\balter\s+table\b", re.IGNORECASE)
_NAIVE_NOW = re.compile(r"\bdatetime\.now\(\s*\)")
_UTC_NAIVE = re.compile(r"\bdatetime\.(utcnow|utcfromtimestamp)\(")
_SCHEDULE = re.compile(r"(quartz_cron_expression|\bcron\b\s*[:=]|\bschedule\b\s*[:=]|"
                       r"\bschedule_interval\b|\bpause_status\b)", re.IGNORECASE)
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_NOTIFY = re.compile(r"(notification|on_failure|on_success|on_start|recipients|alert|"
                     r"email)", re.IGNORECASE)
_IGNORED = (re.compile(r"(^|/)\.env$"), re.compile(r"(^|/)__pycache__/"),
            re.compile(r"\.pyc$"), re.compile(r"(^|/)\.venv/"), re.compile(r"\.log$"))
_SPLIT = re.compile(r"\btrain_test_split\(")
_RANDOMIZED = re.compile(r"\b(train_test_split|KFold|StratifiedKFold|ShuffleSplit|"
                         r"RandomForest\w*|ExtraTrees\w*|GradientBoosting\w*|XGB\w*|"
                         r"LGBM\w*|IsolationForest|MLPClassifier|MLPRegressor)\(")


def _finding(rid: str, location: str, evidence: str, message: str = "") -> Finding:
    from adra import rubric

    item = rubric.get(rid)
    return item.to_finding(evidence=evidence, source="engineering_scan", location=location) \
        if not message else Finding(severity=item.severity, category=item.category,
                                    message=message, location=location, evidence=evidence,
                                    source="engineering_scan", rubric_id=item.id,
                                    impact=item.impact)


def engineering_scan(diff: str, *, ci_duration_s: float | None = None,
                     ci_timeout_s: float | None = None, min_margin: float = 0.2) -> ToolResult:
    """Run every deterministic engineering and model check over the added lines."""
    findings: list[Finding] = []
    files = parse_unified(diff)
    checked = 0
    for f in files:
        if any(rx.search(f.path) for rx in _IGNORED) and f.change_type != "delete":
            findings.append(_finding("ignored_path_committed", f.path,
                                     f"{f.change_type} {f.path}"))
        in_notify = False
        for ln in f.lines:
            if ln.kind != "add":
                continue
            checked += 1
            text, loc = ln.text, f"{f.path}:{ln.new_line}"
            if _ALTER.search(text):
                findings.append(_finding("schema_change_by_alter", loc, text.strip()))
            if _NAIVE_NOW.search(text) or _UTC_NAIVE.search(text):
                findings.append(_finding("timezone_naive_datetime", loc, text.strip()))
            if _SCHEDULE.search(text):
                findings.append(_finding("schedule_change", loc, text.strip()))
            if _NOTIFY.search(text):
                in_notify = True
            if in_notify and (m := _EMAIL.search(text)):
                findings.append(_finding("personal_notification_recipient", loc, m.group(0)))
            if _SPLIT.search(text) and not re.search(r"shuffle\s*=\s*False", text):
                findings.append(_finding("temporal_split", loc, text.strip()))
            if _RANDOMIZED.search(text) and "random_state" not in text \
                    and not re.search(r"shuffle\s*=\s*False", text):
                findings.append(_finding("reproducibility_seed", loc, text.strip()))
    data: dict[str, Any] = {"files": len(files), "added_lines": checked}
    if ci_duration_s is not None and ci_timeout_s:
        margin = 1 - float(ci_duration_s) / float(ci_timeout_s)
        data["ci_margin"] = round(margin, 4)
        if margin < min_margin:
            findings.append(_finding(
                "ci_time_margin", "",
                f"duration {ci_duration_s}s of a {ci_timeout_s}s limit: margin "
                f"{margin:.0%} < {min_margin:.0%}"))
    return ToolResult(tool="engineering_scan", findings=findings, data=data)


__all__ = ["engineering_scan"]
