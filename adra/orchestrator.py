"""The orchestrator: a small explicit state machine implementing the spine

    plan -> ground -> generate -> CRITIC -> (revise -> CRITIC)* -> decide

The graph is deliberately a readable, framework-free state machine rather than a
heavy agent runtime; node contracts stay stable if it is ever wrapped. The critic is
mandatory and blocking: an artifact is only ``accepted`` when the critic returns
clean; otherwise the loop revises up to ``max_rounds`` and then ``escalate``s to a
human (it never silently approves). A run whose blockers all come from deterministic
grounding escalates after one critic pass, since no revision of the draft can clear
them. Every node emits typed events into the run record.

The loop itself lives in :mod:`adra.run` (the run handle); :class:`Orchestrator` is the
earlier entry point, kept and rebuilt on the handle.
"""

from __future__ import annotations

from typing import Any

from adra.config import Settings
from adra.llm import ChatModel, ModelRouter
from adra.provenance import RunRecord
from adra.run import RunCancelled, RunHandle, start_run_sync
from adra.state import RunState


class Orchestrator:
    """Runs one skill through the adversarial loop and returns the state and the record."""

    def __init__(self, settings: Settings, model: ChatModel | None = None):
        self.settings = settings
        # An explicit model (tests / single-model runs) wins for every role; otherwise the
        # router resolves a model per role, so the flow can orchestrate across providers.
        self._fixed = model
        self.router = ModelRouter(settings)

    def start(self, skill: str, intake: dict[str, Any] | None = None, **kwargs: Any) -> RunHandle:
        """Start a run on its own thread and return its handle (see :mod:`adra.run`)."""
        return start_run_sync(skill, intake, settings=self.settings, model=self._fixed,
                              **kwargs)

    def run(self, skill: str, intake: dict[str, Any]) -> tuple[RunState, RunRecord]:
        """Run to the end and return ``(state, record)``. A failed run re-raises its
        original exception; a cancelled run raises :class:`adra.run.RunCancelled`."""
        handle = self.start(skill, intake)
        result = handle.result()
        if result.status == "failed":
            if handle.exception is not None:
                raise handle.exception
            raise RuntimeError(result.error.message if result.error else "run failed")
        if result.status == "cancelled":
            raise RunCancelled(None)
        assert result.state is not None and result.record is not None
        return result.state, result.record
