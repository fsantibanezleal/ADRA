"""The adversarial critic (blocking).

The formalization of "don't infer, diagnose". The critic *attacks* the draft, not
approves it. It runs a deterministic red-team pass first (the hard floor), then an
LLM pass for the semantic criteria. Both passes are driven by the **same shared
rubric** (:mod:`adra.rubric`), so "what we check" never diverges between code and
prompt. The critic's role prompt is externalized (`prompts/critic.md`).

Model findings are mapped to rubric items: a known ``rubric_id`` takes the item's
severity and category; an unknown or missing id is recorded as ``semantic`` (MAJOR) with
the id kept in the evidence; a finding whose item is not blocking becomes an advisory.
"""

from __future__ import annotations

import json
import re
from typing import Any

from adra import rubric
from adra.filters import apply_filters
from adra.llm import ChatModel, invoke_text
from adra.nodes import Node
from adra.state import CriticVerdict, Finding, RunState, Severity
from adra.tools import lang_tools
from adra.utils import load_prompt, parse_json

# Phrases that assert a cause/outcome without evidence -> demand a second method.
# "likely" is deliberately absent: the overclaim_language rubric item asks decision-support
# output to frame findings as likelihood / risk / recommendation, so the hard floor must
# not reject that framing.
_UNVERIFIED_RE = re.compile(
    r"\b(probably|i assume|should be fine|seems? to|no access|can'?t read|"
    r"must be because|that'?s because)\b", re.IGNORECASE)

SEMANTIC = "semantic"


def _draft_text(state: RunState) -> str:
    """Flatten the authored part of the current draft (str or structured) to searchable
    text; the tool findings a skill copies into its draft are tool output, not authored
    text, so they are left out."""
    draft = state.draft
    if isinstance(draft, dict):
        return " ".join(str(v) for k, v in draft.items() if k != "deterministic_findings")
    return str(draft or "")


def _skill(state: RunState) -> Any:
    from adra.skills import resolve_skill

    try:
        return resolve_skill(state.skill)
    except (KeyError, ValueError):
        return None


def rubric_items(state: RunState) -> list[rubric.RubricItem]:
    """The rubric items of the run's skill: a playbook's own subset, or every item that
    applies to the skill (packs applied, disabled items left out)."""
    ids = getattr(_skill(state), "rubric_ids", None)
    if ids is None:
        return rubric.for_skill(state.skill)
    enabled = {it.id for it in rubric.for_skill(state.skill)} | set(ids)
    disabled = set(getattr(rubric._active(), "disabled", {}) or {})
    return [it for i in ids if i in enabled and i not in disabled
            and (it := rubric.find(i)) is not None]


def requires_ci_reproduction(state: RunState) -> bool:
    """The exact CI reproduction check applies when the skill grounds CI itself or the
    intake declares a CI command (and the rubric item applies to the skill)."""
    if "exact_ci_repro" not in {it.id for it in rubric_items(state)}:
        return False
    skill = _skill(state)
    return bool(getattr(skill, "grounds_ci", False) or state.intake.get("ci_command"))


def deterministic_attacks(state: RunState) -> list[Finding]:
    """Run the deterministic red-team pass over draft + grounding (the hard floor).

    Combines (a) blocking findings already raised by the grounding tools and (b) the
    critic-level rubric checks that need the draft text or the skill context. Every
    finding's text comes from the shared rubric, so messages are single-sourced.

    Returns:
        Blocking :class:`~adra.state.Finding` objects; empty means the pass cleared.
    """
    blocking: list[Finding] = []

    # (a) Unresolved blocking findings from the deterministic tools.
    for result in state.grounding.values():
        blocking.extend(result.blocking)

    text = _draft_text(state)

    # (b) Critic-level rubric checks.
    if m := _UNVERIFIED_RE.search(text):
        blocking.append(rubric.get("unverified_claim").to_finding(evidence=f"'{m.group(0)}'"))

    if requires_ci_reproduction(state):
        ci = state.grounding.get("ci_command")
        if ci is None:
            blocking.append(rubric.get("exact_ci_repro").to_finding(
                evidence="no CI command declared for this review"))
        elif not ci.ran:
            blocking.append(rubric.get("exact_ci_repro").to_finding(
                evidence=f"CI not reproduced: {ci.reason}"))

    if "no access" in text.lower() or "permission denied" in text.lower():
        # Probes are stored per-hypothesis (probe_01, probe_02, …), so scan all grounding
        # for any SQL probe that carries a preflight checklist but returned no rows.
        for res in state.grounding.values():
            if res.tool == "sql_probe" and not res.data.get("rows") and "preflight" in res.data:
                blocking.append(rubric.get("unverifiable_no_access").to_finding())
                break

    # Language + AI-session-leak scan over the draft text itself.
    blocking.extend(lang_tools.scan_language(text, kind="doc", location="draft").blocking)
    return blocking


def _system(skill: str, state: RunState | None = None) -> str:
    """Build the critic system prompt: the externalized role (a pack may supply it), the
    skill's rubric, and the standards the run's rules packs supply."""
    base = load_prompt("critic") or "You are an adversarial reviewer. Break the draft."
    items = rubric_items(state) if state is not None else rubric.for_skill(skill)
    text = f"{base}\n\n## Criteria for `{skill}` (the rubric)\n{rubric.render_block(items)}"
    standards = getattr(rubric._active(), "standards", ()) or ()
    if standards:
        text += "\n\n## Standards (rules packs)\n" + "\n\n".join(
            f"### {name}\n{body.strip()}" for name, body, _ in standards)
    return text


def map_model_finding(raw: Any) -> Finding:
    """Map one finding of the model to a rubric item (see the module docstring)."""
    if isinstance(raw, dict):
        rid = str(raw.get("rubric_id") or raw.get("id") or "").strip()
        message = str(raw.get("message") or raw.get("finding") or raw.get("text") or "").strip()
        if not message:
            message = json.dumps(raw, ensure_ascii=False, sort_keys=True)
        location = str(raw.get("location") or "")
        evidence = str(raw.get("evidence") or "")
        fix = str(raw.get("suggested_fix") or "")
        impact = str(raw.get("impact") or "")
    else:
        rid, message, location, evidence, fix, impact = "", str(raw), "", "", "", ""
    item = rubric.find(rid) if rid else None
    if item is not None:
        return Finding(severity=item.severity, category=item.category, message=message,
                       location=location, evidence=evidence, suggested_fix=fix,
                       source="critic-llm", rubric_id=item.id, impact=impact or item.impact)
    if rid and rid != SEMANTIC:
        note = f"model rubric_id {rid!r} is not in the rubric"
        evidence = f"{note}; {evidence}" if evidence else note
    return Finding(severity=Severity.MAJOR, category=SEMANTIC, message=message,
                   location=location, evidence=evidence, suggested_fix=fix,
                   source="critic-llm", rubric_id=SEMANTIC, impact=impact)


def llm_critique(model: ChatModel, system: str, state: RunState) -> tuple[list[Finding], str]:
    """Ask the model for semantic attacks the deterministic pass cannot encode.

    Returns:
        ``(findings, notes)``: every finding the model raised, mapped to the rubric
        (blocking and advisory alike).
    """
    user = (
        "Adversarially review this draft against the criteria. Try to BREAK it. "
        "Return JSON {clean: bool, blocking: [{rubric_id, message, location, evidence}], "
        "notes: str}; rubric_id is the criterion id in backticks, or \"semantic\".\n\n"
        f"SKILL: {state.skill}\nGROUNDING: {state.to_dict()['grounding']}\nDRAFT: {state.draft}")
    data = parse_json(invoke_text(model, system, user, node=Node.CRITIC))
    raw = data.get("blocking", []) if isinstance(data, dict) else []
    findings = [map_model_finding(item) for item in (raw if isinstance(raw, list) else [raw])]
    return findings, str(data.get("notes", "")) if isinstance(data, dict) else ""


_SEVERITY_RANK = {Severity.BLOCKER: 0, Severity.MAJOR: 1, Severity.MINOR: 2, Severity.NIT: 3}


def _rank(findings: list[Finding]) -> list[Finding]:
    """Order findings most-severe first (stable within a severity)."""
    return sorted(findings, key=lambda f: _SEVERITY_RANK.get(f.severity, 9))


def _dedupe(findings: list[Finding]) -> list[Finding]:
    """Drop duplicates by (category, message, location), preserving order: one rubric
    item at two locations is two findings."""
    seen: set[tuple[str, str, str]] = set()
    out: list[Finding] = []
    for f in findings:
        key = (f.category, f.message, f.location)
        if key not in seen:
            seen.add(key)
            out.append(f)
    return out


def refute_candidates(refuter: ChatModel, state: RunState,
                      candidates: list[Finding]) -> list[Finding]:
    """Refutation gate (the "kill mandate"): try to DISPROVE each semantic candidate.

    For every candidate finding the refuter is asked to prove it false, already
    handled, or unsupported by the evidence; only candidates it CANNOT refute survive.
    This trades a little recall for precision (LLMs optimize plausibility, not
    correctness), following the Refute-or-Promote pattern. Pair it with a cross-family
    refuter (``ADRA_MODEL_REFUTE``) to catch correlated blind spots. Deterministic
    findings never reach here: the hard floor is ground truth and is never re-litigated.

    Returns:
        The surviving (non-refuted) findings, in their original order.
    """
    if not candidates:
        return candidates
    system = load_prompt("refute") or (
        "You are a refuter. Try to DISPROVE the candidate finding. It survives only if "
        "it cannot be refuted with an independent second method.")
    survivors: list[Finding] = []
    for f in candidates:
        user = (
            "Try to REFUTE this candidate finding. Return JSON {refuted: bool, reason: str}. "
            "It is refuted only if it is false, already handled, or unsupported by the "
            "evidence in the grounding/draft.\n\n"
            f"SKILL: {state.skill}\nGROUNDING: {state.to_dict()['grounding']}\n"
            f"DRAFT: {state.draft}\nCANDIDATE: {f.message}")
        data = parse_json(invoke_text(refuter, system, user, node=Node.CRITIC))
        if not bool(data.get("refuted", False)):
            survivors.append(f)
    return survivors


def is_grounding_only(blocking: list[Finding], state: RunState) -> bool:
    """True when every blocker is a finding of a grounding tool or the exact CI
    reproduction check: a revision of the draft cannot clear any of them."""
    grounded = {id(f) for f in state.grounding_findings()}
    return bool(blocking) and all(
        id(f) in grounded or f.rubric_id == "exact_ci_repro" for f in blocking)


def criticize(model: ChatModel, state: RunState, settings=None,
              refuter: ChatModel | None = None) -> CriticVerdict:
    """Full critic pass: deterministic rubric (hard floor) + LLM semantic attacks,
    optionally aggregated over several passes and filtered by a refutation gate.

    Args:
        model: The chat model for the semantic pass.
        state: The current run state (grounding already executed).
        settings: Optional run settings. When given, ``critic_runs`` aggregates that
            many independent semantic passes (self-consistency, higher recall) and
            ``refute`` enables the refutation gate (higher precision). When omitted,
            behaves as a single semantic pass (backward compatible).
        refuter: Optional chat model for the refutation gate; defaults to ``model``.
            Set a different family (``ADRA_MODEL_REFUTE``) for the Cross-Model Critic.

    Returns:
        A :class:`~adra.state.CriticVerdict`; ``clean`` is True only when no blocking
        finding survives. Findings are deduped by (category, message) and ranked
        most-severe first; non-blocking model findings are kept as advisories.
    """
    system = _system(state.skill, state)
    runs = max(1, getattr(settings, "critic_runs", 1)) if settings is not None else 1

    # Semantic candidates, optionally aggregated over independent passes (recall).
    found_all: list[Finding] = []
    notes_parts: list[str] = []
    for _ in range(runs):
        found, notes = llm_critique(model, system, state)
        found_all.extend(found)
        if notes:
            notes_parts.append(notes)
    semantic = _dedupe([f for f in found_all if f.is_blocking])
    advisories = _dedupe([f for f in found_all if not f.is_blocking])

    # Refutation gate over the SEMANTIC candidates only (precision); the deterministic
    # hard floor is never refuted. Skipped offline (mock) where refutation is a no-op.
    if (settings is not None and getattr(settings, "refute", False)
            and getattr(settings, "provider", "mock") != "mock"):
        semantic = refute_candidates(refuter or model, state, semantic)

    found = _dedupe(deterministic_attacks(state) + semantic)
    # The finding filter (I-11): after the critic, before the decision. Kept and filtered
    # findings both reach the record; the decision reads the filtered verdict.
    rules = getattr(settings, "rules", None) or rubric._active()
    if rules is None:
        from adra.rules_pack import builtin_rules

        rules = builtin_rules()
    outcome = apply_filters(found + advisories, intake=state.intake, rules=rules,
                            deterministic_ids=rubric.DETERMINISTIC_IDS)
    blocking = _rank([f for f in outcome.kept if f.is_blocking])
    advisories = [f for f in outcome.kept if not f.is_blocking]
    attacks = [it.id for it in rubric_items(state)]
    return CriticVerdict(clean=not blocking, blocking=blocking, attacks_tried=attacks,
                         notes=" ".join(notes_parts), advisories=advisories,
                         grounding_only=is_grounding_only(blocking, state),
                         filtered=outcome.filtered)
