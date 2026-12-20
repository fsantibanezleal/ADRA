"""code_review skill.

Deterministic-first: run the language / leak scan over the added lines of the diff, the
test discoverability check, the deletion scan (deleted files, dropped tables, removed
public functions), the engineering scan (the engineering and model rubric items a diff
settles) and (when declared) the project's exact CI command, then let the model
add semantic findings on top of that grounded floor. The output is the shared review
report (:mod:`adra.report`): the intended change, then one table sorted by severity.
"""

from __future__ import annotations

from typing import Any

from adra import report
from adra.config import Settings
from adra.llm import ChatModel, invoke_text
from adra.nodes import Node
from adra.skills.base import GroundStep, Skill, load_prompt
from adra.state import RunState
from adra.tools import (
    ci_tools,
    discovery_tools,
    engineering_tools,
    lang_tools,
    revision_tools,
)
from adra.utils import parse_json


class CodeReviewSkill(Skill):
    name = "code_review"
    grounds_ci = True

    def plan(self, model, settings, state):
        return {"skill": self.name,
                "tools": ["lang_scan", "test_discovery", "deletion_scan", "engineering_scan",
                          "ci_command"]}

    def ground_steps(self, settings: Settings, state: RunState) -> list[GroundStep]:
        diff = state.intake.get("diff", "")
        i = state.intake
        steps: list[GroundStep] = [
            ("lang_scan", lambda: lang_tools.scan_diff(diff)),
            ("test_discovery", lambda: discovery_tools.check_test_discovery(
                discovery_tools.added_paths(diff))),
            ("deletion_scan", lambda: revision_tools.deletion_scan(diff)),
            # The engineering rubric items a diff settles (I-24); CI margin when declared.
            ("engineering_scan", lambda: engineering_tools.engineering_scan(
                diff, ci_duration_s=i.get("ci_duration_s"), ci_timeout_s=i.get("ci_timeout_s"))),
        ]
        if (ci_cmd := state.intake.get("ci_command")):
            steps.append(("ci_command", lambda: ci_tools.run_ci_command(
                ci_cmd, repo=settings.repo_path,
                allow_external=settings.allow_external_calls,
                fixture=state.intake.get("ci_fixture"), policy=settings.command_policy)))
        return steps

    def generate(self, model: ChatModel, settings, state) -> dict[str, Any]:
        system = load_prompt("code_review") or "You are a senior code reviewer."
        user = (
            "Review this diff. Return JSON {summary: str, semantic_findings: "
            "[{rubric_id, severity, category, message, location, impact}]}; location is "
            "path:line of the change. Only add findings the deterministic tools cannot "
            "settle.\n\n"
            f"GROUNDING: {state.to_dict()['grounding']}\n\nDIFF:\n{state.intake.get('diff','')}")
        data = parse_json(invoke_text(model, system, user, node=Node.CODE_REVIEW))
        return self.enforce(settings, state, {
            "summary": data.get("summary", ""),
            "semantic_findings": data.get("semantic_findings", []),
        })

    def enforce(self, settings, state: RunState, draft: Any) -> Any:
        # The deterministic findings are tool output: a revision can never edit them.
        if isinstance(draft, dict):
            draft = {**draft, "deterministic_findings":
                     [f.to_dict() for f in state.grounding_findings()]}
        return draft

    def finalize(self, settings, state: RunState) -> dict[str, str]:
        d = state.draft if isinstance(state.draft, dict) else {}
        return {"review.md": report.render_for(state, f"Code review ({state.decision})",
                                               summary=str(d.get("summary", "")))}
