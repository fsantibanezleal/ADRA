"""The run context: what engine code running inside a run can reach.

A run executes on its own worker thread with a :class:`RunContext` bound in a context
variable. Deterministic tools, the command helper and the model seam use it to emit
events, to honor a cancel request, and to read the run's own settings (for example the
command policy), so nothing inside a run needs process-global state such as
``os.environ``. Outside a run, :func:`current` returns ``None`` and every helper falls
back to its standalone behavior.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from adra.events import NodeFinishedPayload, NodeStartedPayload
from adra.provenance import jsonable

if TYPE_CHECKING:
    from adra.config import Settings
    from adra.llm import ChatModel


class RunCancelled(Exception):
    """Raised at the next node boundary or tool call after a cancel request."""

    def __init__(self, node: str | None = None, command: list[str] | None = None) -> None:
        super().__init__(f"run cancelled at {node}" if node else "run cancelled")
        self.node = node
        self.command = command


@dataclass
class NodeScope:
    """Collects the ``detail`` of a ``node.finished`` event while a node runs."""

    detail: dict[str, Any] = field(default_factory=dict)


class RunContext:
    """Per-run state reachable from engine code on the run's worker thread."""

    def __init__(self, *, run_id: str, settings: Settings, cancel_event: threading.Event,
                 emit: Callable[[str, Any], Any], last_seq: Callable[[], int],
                 models: dict[str, ChatModel], model_ids: dict[str, str]) -> None:
        self.run_id = run_id
        self.settings = settings
        self.cancel_event = cancel_event
        self._emit = emit
        self._last_seq = last_seq
        self.models = models
        self.model_ids = model_ids
        self.current_node: str | None = None
        self.failed_node: str | None = None

    @property
    def last_seq(self) -> int:
        """The sequence number of the last event emitted by this run."""
        return self._last_seq()

    @property
    def cancel_requested(self) -> bool:
        return self.cancel_event.is_set()

    def emit(self, event_type: str, payload: Any) -> Any:
        return self._emit(event_type, payload)

    def check_cancel(self, node: str | None = None) -> None:
        if self.cancel_event.is_set():
            raise RunCancelled(node or self.current_node)

    def model(self, role: str) -> ChatModel:
        return self.models[role]

    def model_id(self, role: str) -> str:
        return self.model_ids.get(role, "")

    @contextmanager
    def node(self, name: str, round_: int = 0) -> Iterator[NodeScope]:
        """Run one loop node: honor a pending cancel, then emit ``node.started`` and,
        whatever happens, ``node.finished`` with its outcome and duration."""
        self.check_cancel(name)
        scope = NodeScope()
        self.current_node = name
        self.emit("node.started", NodeStartedPayload(node=name, round=round_))
        started = time.perf_counter()
        outcome = "ok"
        try:
            yield scope
        except RunCancelled:
            outcome = "cancelled"
            raise
        except BaseException:
            outcome = "failed"
            self.failed_node = name
            raise
        finally:
            self.emit("node.finished", NodeFinishedPayload(
                node=name, round=round_, outcome=outcome,
                duration_ms=(time.perf_counter() - started) * 1000.0,
                detail=jsonable(scope.detail)))
            self.current_node = None


_CURRENT: ContextVar[RunContext | None] = ContextVar("adra_run_context", default=None)


def current() -> RunContext | None:
    """The context of the run executing on this thread, or ``None`` outside a run."""
    return _CURRENT.get()


def bind(ctx: RunContext) -> Token[RunContext | None]:
    return _CURRENT.set(ctx)


def unbind(token: Token[RunContext | None]) -> None:
    _CURRENT.reset(token)


def check_cancel(node: str | None = None) -> None:
    """Raise :class:`RunCancelled` when the current run has a pending cancel request."""
    ctx = current()
    if ctx is not None:
        ctx.check_cancel(node)
