"""Declarative skills built from playbooks (improvement I-08).

A playbook (``playbooks/*.yaml`` of a rules pack, or a playbook directory) declares a skill
as data: a JSON Schema for its intake, grounding steps over the engine's registered tools
(:mod:`adra.tools.registry`), the rubric subset its critic attacks, the generation prompt,
and artifact templates with ``{{field}}`` substitution. It runs through the same loop as a
built-in skill: plan (the intake is validated), ground, generate, critic, revise, finalize.
A playbook never adds code: an unknown tool, argument, rubric id or template field refuses
it when it is loaded (:func:`adra.rules_pack.validate_playbook`).
"""

from __future__ import annotations

import json
from typing import Any

from adra import report, rubric
from adra.llm import invoke_text
from adra.nodes import Node
from adra.rules_pack import TEMPLATE_FIELD_RE, PlaybookError, PlaybookSpec
from adra.skills.base import GroundStep, Skill
from adra.state import RunState
from adra.tools.registry import DATA_TOOLS, TOOLS, resolve_args
from adra.utils import parse_json

__all__ = ["PlaybookError", "PlaybookSkill"]


class PlaybookSkill(Skill):
    """A skill whose steps a :class:`~adra.rules_pack.PlaybookSpec` declares."""

    def __init__(self, spec: PlaybookSpec, origin: str = "") -> None:
        self.spec = spec
        self.name = spec.name
        self.grounds_ci = spec.grounds_ci
        self.rubric_ids: tuple[str, ...] = tuple(spec.rubric)
        self.origin = origin or f"playbook {spec.name}"

    def plan(self, model, settings, state: RunState) -> dict[str, Any]:
        import jsonschema

        validator = jsonschema.Draft202012Validator(self.spec.intake)
        errors = sorted(validator.iter_errors(state.intake), key=lambda e: list(e.path))
        if errors:
            raise ValueError(f"the intake does not match playbook {self.name!r}: "
                             f"{errors[0].message}")
        # A step that reads data needs the run's DataProvider: stop before grounding.
        data_steps = [step.name for step in self.spec.ground if step.tool in DATA_TOOLS]
        if data_steps:
            from adra.connectors import data_provider_of
            from adra.connectors.base import DataProviderMissing

            if data_provider_of(settings) is None:
                raise DataProviderMissing(
                    f"playbook {self.name!r} reads data in step(s) {data_steps}: configure "
                    "Settings.data_provider (CLI --data)")
        return {"skill": self.name, "playbook_version": self.spec.version,
                "tools": [step.tool for step in self.spec.ground]}

    def ground_steps(self, settings, state: RunState) -> list[GroundStep]:
        steps: list[GroundStep] = []
        for step in self.spec.ground:
            tool = TOOLS[step.tool]
            args = resolve_args(step.args, state.intake)
            steps.append((step.name, lambda tool=tool, args=args: tool.call(args, settings)))
        return steps

    def generate(self, model, settings, state: RunState) -> dict[str, Any]:
        system = (f"{self.spec.prompt.strip()}\n\n## Criteria for `{self.name}` (the rubric)\n"
                  f"{rubric.prompt_block(self.name, self.rubric_ids)}")
        user = (
            "Return JSON {summary: str, semantic_findings: [{rubric_id, severity, message, "
            "location, evidence, impact}]}. Only add findings the deterministic tools cannot "
            "settle; every finding names a criterion id from the rubric.\n\n"
            f"GROUNDING: {state.to_dict()['grounding']}\n\nINTAKE: "
            f"{json.dumps(state.intake, ensure_ascii=False, default=str, sort_keys=True)}")
        data = parse_json(invoke_text(model, system, user, node=Node.PLAYBOOK))
        return self.enforce(settings, state, {
            "summary": str(data.get("summary", "")),
            "semantic_findings": data.get("semantic_findings", []) or [],
        })

    def enforce(self, settings, state: RunState, draft: Any) -> Any:
        if isinstance(draft, dict):
            draft = {**draft, "deterministic_findings":
                     [f.to_dict() for f in state.grounding_findings()]}
        return draft

    def finalize(self, settings, state: RunState) -> dict[str, str]:
        rows, filtered = report.collect(state)
        draft = state.draft if isinstance(state.draft, dict) else {}
        fields = {
            "skill": self.name, "decision": state.decision,
            "summary": str(draft.get("summary", "")),
            "intended_change": report.intended_change(state.intake),
            "findings": report.findings_table(rows),
            "filtered": report.filtered_table(filtered) or "No finding was filtered.",
        }
        return {name: TEMPLATE_FIELD_RE.sub(lambda m: fields.get(m.group(1), ""), template)
                for name, template in self.spec.artifacts.items()}
