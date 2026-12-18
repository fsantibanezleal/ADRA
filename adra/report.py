"""The review report (improvement I-10): one renderer for ``code_review`` and ``pr_eval``.

The report opens with the intended change (the intake's declared intent, else the pull
request title), then ONE findings table sorted by severity (then rubric id, location and
message), with the columns Severity, ID, Location, Finding, Impact, Evidence and Source.
Deterministic (tool or critic check) and semantic (model) findings share the table; the
Source column says which. A finding of a code skill without a location reads
``unlocated`` (``repository`` for a repository-level check). A last table lists every
filtered finding with its action, reason and origin. The output is deterministic: the
same run state renders the same bytes.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from adra import rubric
from adra.state import Finding, RunState, Severity

TABLE_HEADER = "| Severity | ID | Location | Finding | Impact | Evidence | Source |"
_TABLE_SEP = "|---|---|---|---|---|---|---|"
FILTER_HEADER = "| Action | ID | Location | Finding | Reason | Origin |"
_FILTER_SEP = "|---|---|---|---|---|---|"
SEVERITY_ORDER = {"blocker": 0, "major": 1, "minor": 2, "nit": 3}
SEMANTIC_SOURCES = frozenset({"critic-llm", "model"})
REPOSITORY_SOURCES = frozenset({"ci_command", "merge_base_health", "bundle_validate",
                                "critic", "removed_keys"})
_EVIDENCE_CHARS = 240


def _cell(text: Any, limit: int | None = None) -> str:
    value = " ".join(str(text or "").split())
    if limit is not None and len(value) > limit:
        value = value[: limit - 3] + "..."
    return value.replace("|", "\\|") or "-"


def source_label(f: Finding) -> str:
    """``semantic (critic)`` / ``semantic (model)`` or ``deterministic (<tool>)``."""
    if f.source in SEMANTIC_SOURCES or f.rubric_id == "semantic":
        return "semantic (critic)" if f.source == "critic-llm" else "semantic (model)"
    return f"deterministic ({f.source or 'critic'})"


def _location(f: Finding, code_skill: bool) -> str:
    if f.location:
        return f.location
    if not code_skill:
        return "-"
    return "repository" if f.source in REPOSITORY_SOURCES else "unlocated"


def _impact(f: Finding) -> str:
    """The finding's impact, else its rubric item's (a tool may build a finding without
    one); empty for a finding without a rubric id."""
    if f.impact:
        return f.impact
    item = rubric.find(f.rubric_id) if f.rubric_id else None
    return item.impact if item is not None else ""


def _key(f: Finding) -> tuple[Any, ...]:
    return (SEVERITY_ORDER.get(f.severity.value, 9), f.rubric_id or f.category,
            f.location, f.message)


def intended_change(intake: dict[str, Any] | None) -> str:
    """The intended-change paragraph: the declared intent, else the title, else a note."""
    intake = intake or {}
    declared = intake.get("intended_change")
    if isinstance(declared, dict) and str(declared.get("intent") or "").strip():
        text = str(declared["intent"]).strip()
        scope = declared.get("scope")
        if scope:
            text += f" Declared scope: {', '.join(map(str, scope)) if isinstance(scope, list) else scope}."
        return text
    if str(intake.get("objective") or "").strip():
        return f"{str(intake['objective']).strip()} (from the pull request title; no intent " \
               "was declared)."
    return "No intended change was declared."


def findings_table(findings: Iterable[Finding], code_skill: bool = True) -> str:
    """The findings table, sorted by severity (``No finding.`` when empty)."""
    rows = sorted(findings, key=_key)
    if not rows:
        return "No finding."
    lines = [TABLE_HEADER, _TABLE_SEP]
    for f in rows:
        lines.append("| " + " | ".join((
            f.severity.value, _cell(f.rubric_id or f.category),
            _cell(_location(f, code_skill)), _cell(f.message), _cell(_impact(f)),
            _cell(f.evidence, _EVIDENCE_CHARS), _cell(source_label(f)))) + " |")
    return "\n".join(lines)


def filtered_table(filtered: Iterable[Any], code_skill: bool = True) -> str:
    """The filtered-findings table (empty string when nothing was filtered)."""
    entries = sorted(filtered, key=lambda e: (_key(e.finding), e.action))
    if not entries:
        return ""
    lines = [FILTER_HEADER, _FILTER_SEP]
    for entry in entries:
        f = entry.finding
        action = entry.action if entry.action != "downgrade" else \
            f"downgrade {entry.original_severity} to {entry.new_severity}"
        lines.append("| " + " | ".join((
            _cell(action), _cell(f.rubric_id or f.category), _cell(_location(f, code_skill)),
            _cell(f.message), _cell(entry.reason), _cell(entry.origin))) + " |")
    return "\n".join(lines)


def render_review(*, title: str, intended: str, findings: Iterable[Finding],
                  deterministic_ids: set[str] | frozenset[str] = frozenset(),
                  filtered: Iterable[Any] = (), code_skill: bool = True,
                  summary: str = "") -> str:
    """Render the report (see the module docstring)."""
    lines = [f"# {title}", "", "## Intended change", "", intended.strip(), ""]
    if summary and summary.strip():
        lines += ["## Summary", "", summary.strip(), ""]
    lines += ["## Findings", "", findings_table(findings, code_skill)]
    table = filtered_table(filtered, code_skill)
    if table:
        lines += ["", "## Filtered findings", "", table]
    return "\n".join(lines) + "\n"


def _draft_findings(draft: Any) -> list[Finding]:
    """The model's own findings in a structured draft (``semantic_findings``)."""
    from adra.critic import map_model_finding

    raw = draft.get("semantic_findings", []) if isinstance(draft, dict) else []
    out = []
    for item in raw if isinstance(raw, list) else []:
        f = map_model_finding(item)
        if isinstance(item, dict) and str(item.get("severity", "")).lower() in SEVERITY_ORDER:
            f.severity = Severity(str(item["severity"]).lower())
        f.source = "model"
        if not f.impact and isinstance(item, dict):
            f.impact = str(item.get("impact") or "")
        out.append(f)
    return out


def collect(state: RunState) -> tuple[list[Finding], list[Any]]:
    """Every finding of a run for its report, and every filter action. The last critic
    verdict's findings are already filtered; the non-blocking tool findings and the
    draft's model findings pass the same filter here."""
    from adra import rubric
    from adra.filters import apply_filters

    verdict = state.critic_history[-1] if state.critic_history else None
    rows: list[Finding] = []
    filtered: list[Any] = []
    if verdict is not None:
        rows += list(verdict.blocking) + list(verdict.advisories)
        filtered += list(getattr(verdict, "filtered", []))
    extra = [f for f in state.grounding_findings() if not f.is_blocking]
    extra += _draft_findings(state.draft)
    rules = _rules()
    result = apply_filters(extra, intake=state.intake, rules=rules,
                           deterministic_ids=rubric.DETERMINISTIC_IDS)
    rows += result.kept
    filtered += result.filtered
    seen: set[tuple[str, str, str, str]] = set()
    unique: list[Finding] = []
    for f in rows:
        key = (f.rubric_id or f.category, f.message, f.location, f.severity.value)
        if key not in seen:
            seen.add(key)
            unique.append(f)
    return unique, filtered


def _rules() -> Any:
    from adra import runtime
    from adra.rules_pack import builtin_rules

    ctx = runtime.current()
    rules = getattr(ctx.settings, "rules", None) if ctx is not None else None
    return rules if rules is not None else builtin_rules()


def render_for(state: RunState, title: str, summary: str = "") -> str:
    """Collect a run's findings and render its report."""
    from adra import rubric

    rows, filtered = collect(state)
    text = render_review(title=title, intended=intended_change(state.intake), findings=rows,
                         deterministic_ids=rubric.DETERMINISTIC_IDS, filtered=filtered,
                         code_skill=True, summary=summary)
    if getattr(state, "re_review", None) is not None:
        from adra.rereview import render_section

        text += "\n" + render_section(state.re_review)
    return text
