"""Base skill contract.

A skill is five small steps the orchestrator calls in order::

    plan -> ground -> generate -> (revise per critic round) -> finalize

Only ``ground`` is LLM-free (deterministic tools, returning ``ToolResult`` objects).
``plan`` / ``generate`` / ``revise`` use the chat model. Defaults are provided so a
concrete skill overrides only what it needs.

Grounding is declared as named steps (:meth:`Skill.ground_steps`) so the run loop can
time each tool, report it as a ``tool.result`` event, and honor a cancel request between
tools. :meth:`Skill.ground` runs the same steps in one call for direct use.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from adra.config import Settings
from adra.llm import ChatModel, MockChatModel, invoke_text
from adra.nodes import Node
from adra.state import CriticVerdict, RunState, ToolResult
from adra.utils import load_prompt, parse_json  # re-exported so skill modules import it from here

__all__ = ["GroundStep", "Skill", "load_prompt"]

GroundStep = tuple[str, Callable[[], ToolResult]]


class Skill:
    """Base class for a capability. Subclasses set ``name`` and override steps."""

    name: str = "base"
    #: True when the skill reproduces the project's CI itself, so a review without the
    #: exact CI command cannot be green (the ``exact_ci_repro`` rubric item).
    grounds_ci: bool = False
    #: The rubric subset the critic attacks (a playbook's own list); ``None`` means every
    #: item that applies to the skill's name.
    rubric_ids: tuple[str, ...] | None = None

    def plan(self, model: ChatModel, settings: Settings, state: RunState) -> dict[str, Any]:
        """Classify the request and declare the tools this skill will ground on."""
        return {"skill": self.name}

    def ground_steps(self, settings: Settings, state: RunState) -> list[GroundStep]:
        """The deterministic tools of this skill as ``(name, call)`` pairs, in order."""
        return []

    def ground(self, settings: Settings, state: RunState) -> dict[str, ToolResult]:
        """Run deterministic tools. Returns a name -> :class:`ToolResult` mapping."""
        return {name: call() for name, call in self.ground_steps(settings, state)}

    def generate(self, model: ChatModel, settings: Settings, state: RunState) -> Any:
        """Produce the draft artifact (str or structured)."""
        raise NotImplementedError

    def enforce(self, settings: Settings, state: RunState, draft: Any) -> Any:
        """Re-apply what the deterministic grounding settles to a draft (used after
        generation and after a model revision); the default keeps the draft as is."""
        return draft

    def revise(self, model: ChatModel, settings: Settings, state: RunState,
               verdict: CriticVerdict) -> Any:
        """Revise the draft given the critic's blocking findings (deterministic).

        The default records the unresolved blockers on the draft, which keeps the
        loop honest (it cannot mask a blocker) and routes to escalation when the
        offline mock cannot actually fix the issue.
        """
        notes = "\n".join(f"- UNRESOLVED: {m}" for m in verdict.messages)
        if isinstance(state.draft, dict):
            return {**state.draft, "_critic_unresolved": verdict.messages}
        return f"{state.draft}\n\n<!-- critic round {state.rounds} -->\n{notes}"

    def revise_draft(self, model: ChatModel, settings: Settings, state: RunState,
                     verdict: CriticVerdict) -> tuple[Any, str]:
        """Revise and say how: ``("custom")`` when the skill overrides :meth:`revise`,
        ``("model")`` when a configured provider rewrote the draft for its blockers, and
        ``("deterministic")`` on the offline mock or when the model's revision could not
        be used."""
        if type(self).revise is not Skill.revise:
            return self.revise(model, settings, state, verdict), "custom"
        if not isinstance(model, MockChatModel):
            revised = self._model_revision(model, settings, state, verdict)
            if revised is not None:
                return self.enforce(settings, state, revised), "model"
        return self.revise(model, settings, state, verdict), "deterministic"

    def _model_revision(self, model: ChatModel, settings: Settings, state: RunState,
                        verdict: CriticVerdict) -> Any | None:
        """Ask the model to rewrite the draft so each blocker is resolved; ``None`` when
        the answer is not a usable draft of the same shape."""
        blockers = "\n".join(
            f"- [{f.severity.value}] {f.rubric_id or f.category}: {f.message}"
            + (f" (at {f.location})" if f.location else "")
            + (f" evidence: {f.evidence}" if f.evidence else "")
            for f in verdict.blocking)
        structured = isinstance(state.draft, dict)
        shape = ("Return the complete revised draft as one JSON object with the same keys."
                 if structured else "Return the complete revised draft as plain text.")
        system = (load_prompt(self.name) or f"You produce {self.name} artifacts.") + (
            "\n\nYou are revising your own draft after an adversarial critic blocked it. "
            "Resolve every blocking finding with a concrete change; never hide or delete a "
            "finding. Findings that come from deterministic tools cannot be argued away.")
        draft = json.dumps(state.draft, ensure_ascii=False, default=str) if structured \
            else str(state.draft)
        user = (f"{shape}\n\nBLOCKING FINDINGS:\n{blockers}\n\nGROUNDING: "
                f"{state.to_dict()['grounding']}\n\nDRAFT:\n{draft}")
        text = invoke_text(model, system, user, node=Node.REVISE)
        if structured:
            data = parse_json(text)
            return data if isinstance(data, dict) and data else None
        text = (text or "").strip()
        return text or None

    def finalize(self, settings: Settings, state: RunState) -> dict[str, str]:
        """Render the accepted/escalated draft into named artifacts."""
        return {"artifact": str(state.draft)}
