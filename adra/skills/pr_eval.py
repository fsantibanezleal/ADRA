"""pr_eval skill.

The first grounding step is *merge-base health* (the destructive failure mode in
our history), then ``bundle validate`` and a language scan. The model produces a
verdict and a structured PR body; any deterministic blocker forces
``changes-requested`` regardless of the model.
"""

from __future__ import annotations

from typing import Any

from adra import report
from adra.config import Settings
from adra.llm import invoke_text
from adra.nodes import Node
from adra.skills.base import GroundStep, Skill, load_prompt
from adra.state import RunState
from adra.tools import bundle_tools, ci_tools, git_tools, lang_tools, revision_tools
from adra.utils import parse_json


def _has_removed_lines(diff: str) -> bool:
    return any(line.startswith("-") and not line.startswith("--- ")
               for line in (diff or "").splitlines())


def _declared_removals(intake: dict[str, Any]) -> list[str]:
    declared = intake.get("intended_change")
    if isinstance(declared, dict):
        return [str(k) for k in declared.get("removed_keys") or []]
    return []

PR_BODY_TEMPLATE = """## Objective
{objective}

## Changes
{changes}

## What is NOT touched
{not_touched}

## Validation
{validation}

## Risks / mitigations
{risks}

## Test plan
{test_plan}

## Work Item
{work_item}
"""


class PrEvalSkill(Skill):
    name = "pr_eval"

    def plan(self, model, settings, state):
        tools = ["merge_base_health", "bundle_validate", "lang_scan"]
        if self._resolves_keys(state.intake):
            tools.append("removed_keys")
        if state.intake.get("ci_command"):
            tools.append("ci_command")
        return {"skill": self.name, "tools": tools}

    @staticmethod
    def _resolves_keys(intake: dict[str, Any]) -> bool:
        return bool(intake.get("revisions")) or _has_removed_lines(intake.get("diff", ""))

    def ground_steps(self, settings: Settings, state: RunState) -> list[GroundStep]:
        i = state.intake
        steps: list[GroundStep] = [
            ("merge_base_health", lambda: git_tools.merge_base_health(
                settings.repo_path, source=i.get("source_branch", "HEAD"),
                target=i.get("target_branch", "develop"), fixture=i.get("git_fixture"))),
            ("bundle_validate", lambda: bundle_tools.bundle_validate(
                settings.repo_path, target=i.get("bundle_target", "dev"),
                allow_external=settings.allow_external_calls, fixture=i.get("bundle_fixture"))),
            ("lang_scan", lambda: lang_tools.scan_language(i.get("pr_body_draft", ""),
                                                           kind="doc")),
        ]
        # Removed declared keys (over_deletion_regression), resolved across the intake's
        # revisions or the two sides of the diff; a key the intake declares is not a blocker.
        if self._resolves_keys(i):
            revisions = i.get("revisions") or {}
            steps.append(("removed_keys", lambda: revision_tools.removed_keys(
                before=revisions.get("before"), after=revisions.get("after"),
                diff="" if revisions else i.get("diff", ""),
                allowed=_declared_removals(i))))
        # A declared CI command is reproduced too (the exact CI rule then applies).
        if (ci_cmd := i.get("ci_command")):
            steps.append(("ci_command", lambda: ci_tools.run_ci_command(
                ci_cmd, repo=settings.repo_path, allow_external=settings.allow_external_calls,
                fixture=i.get("ci_fixture"), policy=settings.command_policy)))
        return steps

    def generate(self, model, settings, state) -> dict[str, Any]:
        system = load_prompt("pr_eval") or "You are a PR reviewer for a data platform."
        user = (
            "Evaluate this PR using the grounding. Return JSON {verdict: "
            "'approve'|'changes-requested', summary, objective, changes, not_touched, "
            "validation, risks, test_plan, work_item}.\n\n"
            f"GROUNDING: {state.to_dict()['grounding']}\nINTAKE: {state.intake}")
        return self.enforce(settings, state, parse_json(
            invoke_text(model, system, user, node=Node.PR_EVAL)))

    def enforce(self, settings, state: RunState, draft: Any) -> Any:
        # A deterministic blocker forces changes-requested, regardless of the model.
        if isinstance(draft, dict):
            has_blocker = any(r.blocking for r in state.grounding.values())
            draft = {**draft, "verdict": "changes-requested" if has_blocker
                     else draft.get("verdict", "changes-requested")}
        return draft

    def finalize(self, settings, state: RunState) -> dict[str, str]:
        d = state.draft or {}
        i = state.intake
        body = PR_BODY_TEMPLATE.format(
            objective=d.get("objective", i.get("objective", "")),
            changes=d.get("changes", ""), not_touched=d.get("not_touched", ""),
            validation=d.get("validation", ""), risks=d.get("risks", ""),
            test_plan=d.get("test_plan", ""), work_item=d.get("work_item", i.get("work_item", "")))
        verdict = report.render_for(
            state, f"PR evaluation: {d.get('verdict', '?')} ({state.decision})",
            summary=str(d.get("summary", "")))
        return {"pr_verdict.md": verdict, "pr_body.md": body}
