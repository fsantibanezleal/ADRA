"""The finding filter (improvement I-11): a stage after the critic, before the decision.

Inputs: the critic's findings, the intake's declared intended change, and the run's
rules (packs). Three sources act, in this order, and the first that applies decides:

1. A rubric item a pack disabled (``disabled: true``): its findings are dropped, with the
   pack and file that disabled it as the origin.
2. A pack filter rule (``filters.yaml``): match by rubric id, path glob, text pattern
   and severity; action ``drop`` or ``downgrade`` to a severity, always with a reason.
3. An intent declaration in the intake (``intended_change.intended``: entries with a
   ``rubric_id``, a ``path`` glob or a ``text`` pattern, and a ``reason``): a matching
   blocking finding is downgraded to ``minor`` with the declared reason; it never
   disappears.

A deterministic BLOCKER is never dropped or downgraded by an intent declaration, and a
pack rule acts on one only when the rule names its rubric id: such a request is recorded
as ``refused`` and the finding stays. Every action (drop, downgrade, refused) is kept in
the run record with its reason and origin, so a filtered finding never disappears.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from adra.events import FilteredFindingRecord, FindingRecord
from adra.state import Finding, Severity
from adra.tools.lang_tools import path_match

INTENT_ORIGIN = "intake:intended_change"
_LINE_SUFFIX = re.compile(r":\d+(?::\d+)?$")


@dataclass(frozen=True)
class FilteredFinding:
    """One filter action on a finding (the finding as it was before the filter)."""

    finding: Finding
    action: str  # "drop" | "downgrade" | "refused"
    reason: str
    origin: str
    original_severity: str
    new_severity: str | None = None

    def to_record(self) -> FilteredFindingRecord:
        return FilteredFindingRecord(
            finding=FindingRecord(**self.finding.to_dict()), action=self.action,
            reason=self.reason, origin=self.origin, original_severity=self.original_severity,
            new_severity=self.new_severity)


@dataclass
class FilterResult:
    kept: list[Finding] = field(default_factory=list)
    filtered: list[FilteredFinding] = field(default_factory=list)


def location_path(location: str) -> str:
    """The path part of a ``path:line`` location."""
    return _LINE_SUFFIX.sub("", location or "")


def _rule_matches(rule: Any, f: Finding) -> bool:
    m = rule.match
    if m.rubric_ids and f.rubric_id not in m.rubric_ids:
        return False
    if m.paths and not any(path_match(location_path(f.location), g) for g in m.paths):
        return False
    if m.text and not re.search(m.text, f"{f.message} {f.evidence}", re.IGNORECASE):
        return False
    return not (m.severities and f.severity.value not in m.severities)


def intent_entries(intake: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The intake's intent declarations (``intended_change.intended``)."""
    declared = (intake or {}).get("intended_change")
    if not isinstance(declared, dict):
        return []
    entries = declared.get("intended") or []
    return [e for e in entries if isinstance(e, dict)
            and any(e.get(k) for k in ("rubric_id", "path", "text"))]


def _intent_matches(entry: dict[str, Any], f: Finding) -> bool:
    if entry.get("rubric_id") and entry["rubric_id"] != f.rubric_id:
        return False
    if entry.get("path") and not path_match(location_path(f.location), str(entry["path"])):
        return False
    return not (entry.get("text")
                and not re.search(str(entry["text"]), f"{f.message} {f.evidence}",
                                  re.IGNORECASE))


def apply_filters(findings: Iterable[Finding], *, intake: dict[str, Any] | None, rules: Any,
                  deterministic_ids: set[str] | frozenset[str]) -> FilterResult:
    """Filter ``findings`` with the rules' disabled items and filter rules, then the
    intake's intent declarations (see the module docstring)."""
    result = FilterResult()
    intents = intent_entries(intake)
    disabled = getattr(rules, "disabled", {}) or {}
    pack_rules = getattr(rules, "filters", ()) or ()
    for f in findings:
        severity = f.severity.value
        if f.rubric_id in disabled:
            origin = disabled[f.rubric_id]
            result.filtered.append(FilteredFinding(
                f, "drop", f"rubric item {f.rubric_id!r} is disabled by rules pack "
                           f"{origin.pack}", str(origin), severity))
            continue
        protected = f.rubric_id in deterministic_ids and f.severity is Severity.BLOCKER
        current, dropped, acted = f, False, False
        for rule, origin in pack_rules:
            if not _rule_matches(rule, current):
                continue
            label = f"{origin}#{rule.id}"
            acted = True
            if protected and f.rubric_id not in rule.match.rubric_ids:
                result.filtered.append(FilteredFinding(
                    f, "refused", f"filter rule {rule.id!r} does not name {f.rubric_id!r}: "
                                  "a deterministic blocker is filtered only by a rule naming "
                                  f"its id (rule reason: {rule.reason})", label, severity))
            elif rule.action == "drop":
                result.filtered.append(FilteredFinding(f, "drop", rule.reason, label, severity))
                dropped = True
            else:
                current = dataclasses.replace(current, severity=Severity(rule.to))
                result.filtered.append(FilteredFinding(f, "downgrade", rule.reason, label,
                                                       severity, rule.to))
            break
        if dropped:
            continue
        if not acted:
            for entry in intents:
                if not _intent_matches(entry, current):
                    continue
                reason = str(entry.get("reason") or "declared as intended")
                if protected:
                    result.filtered.append(FilteredFinding(
                        f, "refused", "an intent declaration never silences a deterministic "
                                      f"blocker (declared: {reason})", INTENT_ORIGIN, severity))
                elif current.is_blocking:
                    current = dataclasses.replace(current, severity=Severity.MINOR)
                    result.filtered.append(FilteredFinding(
                        f, "downgrade", f"declared intended change: {reason}", INTENT_ORIGIN,
                        severity, "minor"))
                break
        result.kept.append(current)
    return result
