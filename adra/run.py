"""The run API (improvement I-03): start a run, watch it, cancel it, re-open it.

    handle = await start_run("code_review", settings=settings,
                             source=PullRequestSource(number=101,
                                                      binding={"provider": "emulator"}))
    async for event in handle.events():
        ...
    result = await handle.wait()

:func:`start_run` (async) and :func:`start_run_sync` return a :class:`RunHandle`: the run
id, its live ``status``, ``cancel()``, ``wait()``, ``events()`` and the ``record_path``.
:func:`run_skill` runs to the end and returns the :class:`RunResult`. A
:class:`RunStore` lists the runs of a directory and re-opens one from its record.

A run executes on its own worker thread with its own settings snapshot (taken when the
handle is created), so concurrent runs never share keys or limits. Each event is
validated against the ``adra-run`` contract (:mod:`adra.events`), appended to the
record file with a flush and an fsync, then handed to the sinks on a separate thread, so
a slow or raising sink never stops or breaks the run. Exactly one terminal event
(``run.decided``, ``run.failed`` or ``run.cancelled``) closes every run.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import json
import queue
import re
import threading
import time
import weakref
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from adra import critic as critic_mod
from adra import runtime
from adra._version import resolve_version
from adra.config import ROLES, Settings
from adra.connectors import build_connector, code_review_intake, connector_name, pr_eval_intake
from adra.connectors.base import ConnectorUnavailable, DraftComment, PostedComment
from adra.events import (
    CONTRACT_VERSION,
    TERMINAL_EVENT_TYPES,
    TERMINAL_STATUSES,
    CriticVerdictPayload,
    FindingRecord,
    RecordNote,
    RunCancelledPayload,
    RunDecidedPayload,
    RunEvent,
    RunFailedPayload,
    RunStartedPayload,
    RunStatus,
    RunSummary,
    TextBlob,
    ToolResultPayload,
    make_event,
    parse_event,
    utc_now,
)
from adra.llm import ChatModel, ModelRouter, needs_key
from adra.provenance import RecordWriter, RunRecord, jsonable, new_run_id, read_record
from adra.runtime import RunCancelled, RunContext
from adra.skills import available as available_skills
from adra.skills import check_run_playbooks, resolve_skill, skill_origin
from adra.skills.base import Skill
from adra.state import CriticVerdict, Finding, RunState

__all__ = [
    "ConnectorUnavailable",
    "ErrorInfo",
    "PullRequestSource",
    "RunCancelled",
    "RunHandle",
    "RunResult",
    "RunStore",
    "StoredRun",
    "new_run_id",
    "run_skill",
    "start_run",
    "start_run_sync",
]

ADRA_VERSION = resolve_version()
PR_SKILLS = ("code_review", "pr_eval")
_SAFE_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_SAFE_BINDING_KEYS = ("owner", "repo", "organization", "project", "base_url", "warehouse_id")

Sink = Callable[[RunEvent], Any]

# Live handles of this process, by record path: a re-opened run reports the live status
# of a run that is still executing here.
_LIVE: weakref.WeakValueDictionary[str, RunHandle] = weakref.WeakValueDictionary()


@dataclass(frozen=True)
class ErrorInfo:
    """Why a run failed: the exception type, its message and the node it failed in."""

    error_type: str
    message: str
    node: str | None = None


@dataclass
class RunResult:
    """The outcome of a run: status, decision, artifacts and where the record is."""

    run_id: str
    status: RunStatus
    decision: str | None
    artifacts: dict[str, str]
    record_path: Path
    summary_path: Path | None = None
    reason: str = ""
    error: ErrorInfo | None = None
    state: RunState | None = field(default=None, repr=False)
    record: RunRecord | None = field(default=None, repr=False)


@dataclass(frozen=True)
class PullRequestSource:
    """Take the intake from a pull request: from a connector ``binding`` (built with the
    run's own credential sources) or from a connector instance (``provider``). A declared
    ``ci_command`` is added to the intake."""

    number: int
    binding: dict[str, Any] | None = None
    provider: Any | None = None
    ci_command: str | list[str] | None = None
    #: A prior run of the same pull request in the run store: the run buckets its findings
    #: against that run's (resolved, still open, new).
    re_review_of: str | None = None

    def connector(self) -> str:
        if self.provider is not None:
            return str(getattr(self.provider, "name", type(self.provider).__name__))
        return connector_name(self.binding or {})

    def descriptor(self) -> dict[str, Any]:
        """What the record says about the source: connector, number and the non-secret
        binding keys (tokens and other credentials are never recorded)."""
        out: dict[str, Any] = {"provider": self.connector(), "number": self.number}
        for key in _SAFE_BINDING_KEYS:
            if self.binding and self.binding.get(key) is not None:
                out[key] = self.binding[key]
        if self.ci_command is not None:
            out["ci_command"] = self.ci_command
        if self.re_review_of is not None:
            out["re_review_of"] = self.re_review_of
        if self.binding and self.binding.get("revision") is not None:
            out["revision"] = self.binding["revision"]
        return out


def _sink_name(sink: Sink, taken: set[str]) -> str:
    base = getattr(sink, "__qualname__", None) or type(sink).__name__
    name, n = base, 2
    while name in taken:
        name, n = f"{base}#{n}", n + 1
    taken.add(name)
    return name


class _SinkDispatcher:
    """Delivers events to the sinks on one daemon thread, in order. A sink that raises is
    counted (and noted once in the record); a sink that awaits gets its own event loop."""

    _STOP = object()

    def __init__(self, sinks: Sequence[Sink]) -> None:
        taken: set[str] = set()
        self.sinks = [(_sink_name(s, taken), s) for s in sinks]
        self.errors: dict[str, int] = {}
        self.first_error: dict[str, tuple[str, int]] = {}
        self.delivered: dict[str, int] = {name: 0 for name, _ in self.sinks}
        self._queue: queue.Queue[Any] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._put = 0

    def put(self, event: RunEvent) -> None:
        if not self.sinks:
            return
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._loop, name="adra-sinks",
                                                daemon=True)
                self._thread.start()
            self._put += 1
        self._queue.put(event)

    def _loop(self) -> None:
        loop: asyncio.AbstractEventLoop | None = None
        try:
            while True:
                event = self._queue.get()
                if event is self._STOP:
                    return
                for name, sink in self.sinks:
                    try:
                        outcome = sink(event)
                        if inspect.isawaitable(outcome):
                            if loop is None:
                                loop = asyncio.new_event_loop()
                            loop.run_until_complete(outcome)
                    except Exception as exc:  # noqa: BLE001 - a sink failure is recorded, never raised
                        with self._lock:
                            self.errors[name] = self.errors.get(name, 0) + 1
                            self.first_error.setdefault(
                                name, (f"{type(exc).__name__}: {exc}", event.seq))
                    finally:
                        with self._lock:
                            self.delivered[name] += 1
        finally:
            if loop is not None:
                loop.close()

    def drain(self, timeout: float) -> dict[str, int]:
        """Wait up to ``timeout`` seconds for every queued event to be delivered; returns
        the number of events each sink has not received yet (empty when drained)."""
        if self._thread is None:
            return {}
        self._queue.put(self._STOP)
        self._thread.join(timeout)
        with self._lock:
            return {name: self._put - done for name, done in self.delivered.items()
                    if self._put - done > 0}


class _Waiters:
    """Async waiters woken from the run thread (``call_soon_threadsafe``)."""

    def __init__(self) -> None:
        self._items: list[tuple[asyncio.AbstractEventLoop, asyncio.Future[None]]] = []

    def add(self, loop: asyncio.AbstractEventLoop) -> asyncio.Future[None]:
        future: asyncio.Future[None] = loop.create_future()
        self._items.append((loop, future))
        return future

    def wake(self) -> None:
        items, self._items = self._items, []
        for loop, future in items:
            try:
                loop.call_soon_threadsafe(_resolve, future)
            except RuntimeError:  # the consumer's loop is closed
                pass


def _resolve(future: asyncio.Future[None]) -> None:
    if not future.done():
        future.set_result(None)


def _finding_record(f: Finding) -> FindingRecord:
    return FindingRecord(**f.to_dict())


def _draft_text(draft: Any) -> str:
    if isinstance(draft, (dict, list)):
        return json.dumps(draft, ensure_ascii=False, default=str)
    return "" if draft is None else str(draft)


def _model_id(model: ChatModel) -> str:
    return getattr(model, "model_id", "") or type(model).__name__


class RunHandle:
    """A run: created queued, started on its own worker thread, ended by exactly one
    terminal event. Implements :class:`adra.events.RunHandleProtocol`."""

    def __init__(self, skill: str, intake: dict[str, Any] | None = None, *,
                 settings: Settings | None = None, source: PullRequestSource | None = None,
                 on_event: Sink | Sequence[Sink] | None = None, model: ChatModel | None = None,
                 run_id: str | None = None) -> None:
        # The settings snapshot carries the rules (packs and playbooks) read when the
        # caller built the settings; the run never reads them again.
        self._settings = (settings if settings is not None else Settings()).snapshot()
        check_run_playbooks(self._settings)
        try:
            impl = resolve_skill(skill, self._settings)
        except ValueError:
            raise ValueError(f"unknown skill {skill!r}; available: "
                             f"{available_skills(self._settings)}") from None
        if source is not None and skill not in PR_SKILLS:
            raise ValueError(f"skill {skill!r} does not take a pull request source "
                             f"(only {', '.join(PR_SKILLS)})")
        if run_id is not None and (not _SAFE_RUN_ID.fullmatch(run_id) or ".." in run_id):
            raise ValueError(f"unsafe run id {run_id!r}: use letters, digits, '.', '_', '-'")
        self._skill_name = skill
        self._impl: Skill = impl
        self._skill_origin = skill_origin(skill, self._settings)
        self._intake = copy.deepcopy(intake) if intake is not None else {}
        self._source = source
        self.id = run_id or new_run_id()
        self._runs_dir = Path(self._settings.runs_dir).resolve()
        self.record_path = self._runs_dir / f"{self.id}.jsonl"
        self.summary_path = self._runs_dir / f"{self.id}.json"
        if self.record_path.exists():
            raise ValueError(f"run {self.id!r} already has a record")
        self._prior = self._resolve_prior(source)

        # Models and the connector are built now, outside the run, from the snapshot.
        requested = self._settings.provider
        self._provider = "mock" if (needs_key(requested)
                                    and self._settings.key_for(requested) is None) else requested
        if model is not None:
            self._models = dict.fromkeys(ROLES, model)
            self._model_ids = dict.fromkeys(ROLES, _model_id(model))
        else:
            self._models, self._model_ids = ModelRouter(self._settings).build_all()
        self._connector: Any = None
        self._connector_error: BaseException | None = None
        if source is not None:
            if source.provider is not None:
                self._connector = source.provider
            else:
                try:
                    self._connector = build_connector(source.binding or {}, self._settings)
                except Exception as exc:  # noqa: BLE001 - reported by the run as ConnectorUnavailable
                    self._connector_error = exc

        sinks: list[Sink] = []
        if callable(on_event):
            sinks = [on_event]
        elif on_event is not None:
            sinks = list(on_event)
        self._dispatcher = _SinkDispatcher(sinks)
        self._writer = RecordWriter(self.record_path)
        self._state = RunState(skill=skill, intake=self._intake)
        self._events: list[RunEvent] = []
        self._lock = threading.RLock()
        self._emit_lock = threading.Lock()
        self._waiters = _Waiters()
        self._cancel_event = threading.Event()
        self._done = threading.Event()
        self._status: RunStatus = "queued"
        self._thread: threading.Thread | None = None
        self._result: RunResult | None = None
        self._terminal_seen = False
        self._started_at: datetime | None = None
        self._t0 = 0.0
        self._decision_reason = ""
        self._final_findings: list[FindingRecord] = []
        self._threads: list[Any] = []
        self.exception: BaseException | None = None
        _LIVE[str(self.record_path)] = self

    def _resolve_prior(self, source: PullRequestSource | None) -> dict[str, Any] | None:
        """The prior run a re-review compares against (``re_review_of`` on the source or
        in the intake), checked before any record exists."""
        from adra.rereview import prior_of

        prior_id = (source.re_review_of if source is not None else None) \
            or self._intake.get("re_review_of")
        if not prior_id:
            return None
        if self._skill_name not in PR_SKILLS:
            raise ValueError(f"re-review applies to {', '.join(PR_SKILLS)}, not "
                             f"{self._skill_name!r}")
        try:
            prior = prior_of(RunStore(self._runs_dir), str(prior_id))
        except KeyError:
            raise ValueError(f"re-review: no decided run {prior_id!r} in the run store") from None
        if source is not None:
            if prior["number"] is not None and int(prior["number"]) != source.number:
                raise ValueError(f"re-review: run {prior_id} reviewed pull request "
                                 f"{prior['number']}, not {source.number}")
            if prior["provider"] and prior["provider"] != source.connector():
                raise ValueError(f"re-review: run {prior_id} read {prior['provider']}, not "
                                 f"{source.connector()}")
        return prior

    # ---- public surface --------------------------------------------------------------
    @property
    def status(self) -> RunStatus:
        return self._status

    @property
    def skill(self) -> str:
        return self._skill_name

    @property
    def done(self) -> bool:
        return self._done.is_set()

    @property
    def cancel_requested(self) -> bool:
        return self._cancel_event.is_set()

    def snapshot(self) -> list[RunEvent]:
        """Every event emitted so far, in order."""
        with self._lock:
            return list(self._events)

    def start(self) -> RunHandle:
        """Start the worker thread (a no-op once started or cancelled)."""
        with self._lock:
            if self._status != "queued" or self._thread is not None:
                return self
            self._status = "running"
            self._t0 = time.perf_counter()
            self._thread = threading.Thread(target=self._run, name=f"adra-run-{self.id}",
                                            daemon=True)
            self._thread.start()
        return self

    def cancel(self) -> RunStatus:
        """Request cancellation. A queued run ends at once (``cancelled``); a running run
        stops at the next node boundary, tool call or model call return and this returns
        ``running``; a finished run is untouched and its final status is returned."""
        with self._lock:
            if self._status in TERMINAL_STATUSES:
                return self._status
            self._cancel_event.set()
            if self._status == "running":
                return "running"
            self._status = "running"  # finalized synchronously below, never by a thread
            self._t0 = time.perf_counter()
        self._emit("run.cancelled", RunCancelledPayload(node=None, phase="queued",
                                                        duration_ms=0.0))
        self._finish("cancelled", None)
        return "cancelled"

    def result(self, timeout: float | None = None) -> RunResult:
        """Block until the run ends and return its result."""
        if self._status == "queued":
            self.start()
        if not self._done.wait(timeout):
            raise TimeoutError(f"run {self.id} still {self._status} after {timeout}s")
        assert self._result is not None
        return self._result

    async def wait(self, timeout: float | None = None) -> RunResult:
        """Await the end of the run and return its result."""
        if self._status == "queued":
            self.start()
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout
        while True:
            with self._lock:
                if self._done.is_set():
                    assert self._result is not None
                    return self._result
                future = self._waiters.add(loop)
            remaining = None if deadline is None else max(0.0, deadline - loop.time())
            try:
                await asyncio.wait_for(future, remaining)
            except TimeoutError:
                raise TimeoutError(f"run {self.id} still {self._status} after {timeout}s") from None

    async def events(self) -> AsyncIterator[RunEvent]:
        """Every event of the run, from the first, as it happens; ends after the
        terminal event. Iterating again after the end replays the stream."""
        loop = asyncio.get_running_loop()
        index = 0
        while True:
            with self._lock:
                batch = self._events[index:]
                finished = self._terminal_seen
                future = None if (batch or finished) else self._waiters.add(loop)
            for event in batch:
                yield event
            index += len(batch)
            if batch:
                continue
            if finished:
                return
            assert future is not None
            await future

    # ---- event emission ----------------------------------------------------------------
    def _emit(self, event_type: str, payload: Any) -> RunEvent:
        with self._emit_lock:
            if self._terminal_seen:
                raise RuntimeError(f"run {self.id}: no event may follow the terminal event")
            seq = len(self._events) + 1
            line = make_event(event_type, run_id=self.id, seq=seq,
                              payload=payload).model_dump_json()
            event = parse_event(line)  # the live copy equals the one read back from disk
            self._writer.append(line)
            with self._lock:
                self._events.append(event)
                if event_type in TERMINAL_EVENT_TYPES:
                    self._terminal_seen = True
                self._waiters.wake()
            self._dispatcher.put(event)
            return event

    def _last_seq(self) -> int:
        return len(self._events)

    # ---- the run -------------------------------------------------------------------------
    def _run(self) -> None:
        ctx = RunContext(run_id=self.id, settings=self._settings,
                         cancel_event=self._cancel_event, emit=self._emit,
                         last_seq=self._last_seq, models=self._models,
                         model_ids=self._model_ids)
        token = runtime.bind(ctx)
        status: RunStatus = "failed"
        error: ErrorInfo | None = None
        try:
            try:
                self._emit("run.started", self._started_payload())
                self._started_at = self._events[0].ts
                self._loop(ctx)
                status = "accepted" if self._state.decision == "accepted" else "escalated"
                self._emit("run.decided", RunDecidedPayload(
                    status=status, reason=self._decision_reason, rounds=self._state.rounds,
                    critic_passes=len(self._state.critic_history), duration_ms=self._elapsed(),
                    artifacts={name: TextBlob.of(body, self._settings.limits.max_text_chars)
                               for name, body in self._state.artifacts.items()},
                    findings=self._final_findings, drafts=list(self._state.drafts),
                    re_review=self._state.re_review, page_set=self._state.page_set))
            except RunCancelled as exc:
                status = "cancelled"
                self._emit("run.cancelled", RunCancelledPayload(
                    node=exc.node or ctx.current_node, phase="running",
                    duration_ms=self._elapsed()))
            except Exception as exc:  # noqa: BLE001 - every failure ends the run with run.failed
                status = "failed"
                self.exception = exc
                error = ErrorInfo(type(exc).__name__, str(exc), ctx.failed_node)
                if not self._terminal_seen and self._events:
                    self._emit("run.failed", RunFailedPayload(
                        error_type=error.error_type, message=error.message,
                        node=error.node, duration_ms=self._elapsed()))
        except Exception as exc:  # noqa: BLE001 - the record itself could not be written
            status = "failed"
            self.exception = self.exception or exc
            error = error or ErrorInfo(type(exc).__name__, str(exc), ctx.failed_node)
        finally:
            runtime.unbind(token)
            self._finish(status, error)

    def _elapsed(self) -> float:
        return max(0.0, (time.perf_counter() - self._t0) * 1000.0)

    def _started_payload(self) -> RunStartedPayload:
        public = self._settings.public_dict()
        if self._provider != self._settings.provider:
            public["provider_requested"] = self._settings.provider
            public["provider_fallback"] = "no API key in the run settings: offline mock"
        intake_text = json.dumps(self._intake, ensure_ascii=False, sort_keys=True, default=str)
        return RunStartedPayload(
            skill=self._skill_name, provider=self._provider, model=self._settings.model,
            models=dict(self._model_ids), adra_version=ADRA_VERSION,
            contract_version=CONTRACT_VERSION, settings=jsonable(public),
            intake=TextBlob.of(intake_text, self._settings.limits.max_text_chars),
            source=self._source.descriptor() if self._source is not None else None,
            rules=jsonable(self._settings.rules.provenance()) if self._settings.rules else None,
            skill_origin=self._skill_origin)

    def _loop(self, ctx: RunContext) -> None:
        """plan -> ground -> generate -> CRITIC -> (revise -> CRITIC)* -> finalize."""
        settings, impl, state = self._settings, self._impl, self._state
        limit = settings.limits.max_text_chars
        if self._source is not None:
            self._fetch_intake(ctx)

        with ctx.node("plan") as scope:
            state.plan = impl.plan(ctx.model("plan"), settings, state)
            scope.detail = {**(state.plan or {}), "model": ctx.model_id("plan")}

        with ctx.node("ground") as scope:
            for name, call in impl.ground_steps(settings, state):
                ctx.check_cancel("ground")
                state.grounding[name] = self._tool_step(ctx, name, call)
            scope.detail = {name: {"ran": r.ran, "findings": len(r.findings),
                                   "blocking": len(r.blocking)}
                            for name, r in state.grounding.items()}

        with ctx.node("generate") as scope:
            state.draft = impl.generate(ctx.model("generate"), settings, state)
            scope.detail = {"model": ctx.model_id("generate")}

        while True:
            with ctx.node("critic", state.rounds) as scope:
                verdict = critic_mod.criticize(ctx.model("critic"), state, settings,
                                               refuter=ctx.model("refute"))
                state.critic_history.append(verdict)
                self._emit("critic.verdict", self._verdict_payload(verdict, state.rounds))
                scope.detail = {"clean": verdict.clean, "blocking": len(verdict.blocking),
                                "grounding_only": verdict.grounding_only,
                                "model": ctx.model_id("critic")}
            if verdict.clean:
                state.decision = "accepted"
                self._decision_reason = "the critic found no blocking finding"
                break
            if verdict.grounding_only:
                state.decision = "escalate"
                ids = sorted({f.rubric_id or f.category for f in verdict.blocking})
                self._decision_reason = (
                    f"every blocking finding comes from deterministic grounding "
                    f"({', '.join(ids)}); a revision of the draft cannot clear it, so the run "
                    f"escalated after {len(state.critic_history)} critic pass(es)")
                break
            if state.rounds >= settings.max_rounds:
                state.decision = "escalate"
                self._decision_reason = (
                    f"{len(verdict.blocking)} blocking finding(s) remain after "
                    f"{state.rounds} revision round(s) (max_rounds={settings.max_rounds})")
                break
            state.rounds += 1
            with ctx.node("revise", state.rounds) as scope:
                state.draft, mode = impl.revise_draft(ctx.model("generate"), settings, state,
                                                      verdict)
                self._emit("revise", {"round": state.rounds, "mode": mode,
                                      "unresolved": verdict.messages,
                                      "draft": TextBlob.of(_draft_text(state.draft), limit)})
                scope.detail = {"mode": mode}

        self._review_outcome()
        with ctx.node("finalize") as scope:
            state.artifacts = impl.finalize(settings, state)
            self._build_drafts()
            scope.detail = {"artifacts": sorted(state.artifacts),
                            "drafts": len(state.drafts),
                            "page_set": state.page_set.root if state.page_set else None}

    def _review_outcome(self) -> None:
        """The run's final findings with their fingerprints, and the re-review buckets."""
        from adra import report, rereview

        state = self._state
        diff = str(state.intake.get("diff") or "")
        rows, _ = report.collect(state)
        texts = {(p, n): t for p, n, t in rereview.added_lines(diff)}
        self._final_rows = rows
        self._final_findings = [
            FindingRecord(**f.to_dict(), fingerprint=rereview.finding_fingerprint(
                f, _cache=texts)) for f in rows]
        if self._prior is not None:
            number = self._source.number if self._source is not None else int(
                self._prior.get("number") or 0)
            state.re_review = rereview.compare(
                self._prior["findings"], [f.model_dump() for f in self._final_findings],
                pr_number=number, prior_run_id=self._prior["run_id"],
                prior_diff=self._prior["diff"], current_diff=diff,
                threads=self._threads, thread_of=self._prior["thread_of"])

    def _build_drafts(self) -> None:
        """Draft comments for a review of a pull request (never posted by the run)."""
        from adra import rereview

        if self._source is None or self._skill_name not in PR_SKILLS:
            return
        state = self._state
        counts = {}
        for f in self._final_findings:
            counts[f.severity] = counts.get(f.severity, 0) + 1
        summary = (f"ADRA {self._skill_name} ({state.decision}): "
                   + (", ".join(f"{n} {s}" for s, n in sorted(counts.items()))
                      if counts else "no finding") + ".")
        if state.re_review is not None:
            r = state.re_review
            summary += (f" Re-review against {r.prior_run_id}: {len(r.resolved)} resolved, "
                        f"{len(r.still_open)} still open, {len(r.new)} new.")
        state.drafts = rereview.build_drafts(
            [f.model_dump() for f in self._final_findings], run_id=self.id,
            pr_number=self._source.number, diff=str(state.intake.get("diff") or ""),
            summary=summary, re_review=state.re_review)

    def _fetch_intake(self, ctx: RunContext) -> None:
        source = self._source
        assert source is not None
        name = source.connector()
        with ctx.node("intake") as scope:
            if self._connector_error is not None:
                exc = self._connector_error
                raise ConnectorUnavailable(
                    f"connector {name} could not be built: {type(exc).__name__}: {exc}")
            probe = getattr(self._connector, "health", None)
            health = probe() if callable(probe) else None
            if health is not None and not health.ok:
                raise ConnectorUnavailable(f"connector {name} is {health.status}: {health.reason}")
            pr = self._connector.get_pull_request(source.number)
            if self._skill_name == "code_review":
                intake = code_review_intake(pr, ci_command=source.ci_command)
            else:
                intake = pr_eval_intake(pr)
                if source.ci_command:
                    intake["ci_command"] = source.ci_command
            if self._prior is not None:
                intake["re_review_of"] = self._prior["run_id"]
                lister = getattr(self._connector, "list_threads", None)
                self._threads = list(lister(source.number)) if callable(lister) else []
            self._state.intake = intake
            scope.detail = {
                "threads": len(self._threads),
                "pr": pr.to_dict(), "health": health.status if health is not None else None,
                "intake": TextBlob.of(json.dumps(intake, ensure_ascii=False, sort_keys=True,
                                                 default=str),
                                      self._settings.limits.max_text_chars).model_dump()}

    def _tool_step(self, ctx: RunContext, name: str, call: Callable[[], Any]) -> Any:
        started = time.perf_counter()
        try:
            result = call()
        except RunCancelled as exc:
            self._emit("tool.result", ToolResultPayload(
                name=name, tool=name, ran=False, reason="cancelled", command=exc.command,
                duration_ms=(time.perf_counter() - started) * 1000.0))
            raise
        except Exception as exc:
            self._emit("tool.result", ToolResultPayload(
                name=name, tool=name, ran=False, reason=f"error: {type(exc).__name__}: {exc}",
                duration_ms=(time.perf_counter() - started) * 1000.0))
            raise
        elapsed = (time.perf_counter() - started) * 1000.0
        output = None
        if result.command is not None or result.output:
            output = TextBlob.of(result.output, self._settings.limits.tool_output_chars)
        self._emit("tool.result", ToolResultPayload(
            name=name, tool=result.tool, ran=result.ran, reason=result.reason,
            command=result.command, exit_code=result.exit_code,
            duration_ms=max(elapsed, result.duration_ms), timed_out=result.timed_out,
            output=output, findings=[_finding_record(f) for f in result.findings],
            data=jsonable(result.log_dict()["data"])))
        return result

    @staticmethod
    def _verdict_payload(verdict: CriticVerdict, round_: int) -> CriticVerdictPayload:
        return CriticVerdictPayload(
            round=round_, clean=verdict.clean, grounding_only=verdict.grounding_only,
            blocking=[_finding_record(f) for f in verdict.blocking],
            advisories=[_finding_record(f) for f in verdict.advisories],
            attacks_tried=list(verdict.attacks_tried), notes=verdict.notes,
            filtered=[entry.to_record() for entry in verdict.filtered])

    # ---- the end -------------------------------------------------------------------------
    def _finish(self, status: RunStatus, error: ErrorInfo | None) -> None:
        events = self.snapshot()
        pending = self._dispatcher.drain(self._settings.limits.sink_drain_timeout_s)
        last = events[-1].seq if events else 0
        try:
            for sink, (message, seq) in sorted(self._dispatcher.first_error.items()):
                self._writer.append(RecordNote(type="record.note", ts=utc_now(),
                                               kind="sink_error", sink=sink,
                                               message=message, after_seq=seq).model_dump_json())
            for sink, count in sorted(pending.items()):
                self._writer.append(RecordNote(
                    type="record.note", ts=utc_now(), kind="sink_timeout", sink=sink,
                    message=f"{count} event(s) not delivered within "
                            f"{self._settings.limits.sink_drain_timeout_s}s when the record "
                            "was sealed; delivery continues in the background",
                    after_seq=last).model_dump_json())
            digest: str | None = self._writer.seal(len(events))
        except OSError:
            digest = None
        record = self._summary(status, error, events, digest)
        summary_path: Path | None = self.summary_path
        try:
            record.write(self._runs_dir)
        except OSError:
            summary_path = None
        decision = self._state.decision if status in ("accepted", "escalated") else None
        self._result = RunResult(
            run_id=self.id, status=status, decision=decision,
            artifacts=dict(self._state.artifacts), record_path=self.record_path,
            summary_path=summary_path, reason=self._decision_reason, error=error,
            state=self._state, record=record)
        with self._lock:
            self._status = status
            self._done.set()
            self._waiters.wake()

    def _summary(self, status: RunStatus, error: ErrorInfo | None, events: list[RunEvent],
                 digest: str | None) -> RunRecord:
        steps: list[dict[str, Any]] = []
        usage: dict[str, int] = {}
        for ev in events:
            if ev.type == "node.finished":
                p = ev.payload
                steps.append({"t": ev.ts.isoformat(), "node": p.node, "kind": p.node,
                              "round": p.round, "outcome": p.outcome,
                              "duration_ms": p.duration_ms, "payload": p.detail})
            elif ev.type == "model.call" and ev.payload.usage is not None:
                for key, value in ev.payload.usage.model_dump().items():
                    if value is not None:
                        usage[key] = usage.get(key, 0) + int(value)
        ended = events[-1].ts if events else utc_now()
        if status in ("accepted", "escalated"):
            steps.append({"t": ended.isoformat(), "node": "decide", "kind": "decide",
                          "round": self._state.rounds, "outcome": "ok", "duration_ms": 0.0,
                          "payload": {"decision": self._state.decision,
                                      "reason": self._decision_reason}})
        started = self._started_at or ended
        return RunRecord(
            skill=self._skill_name, intake=self._state.intake, run_id=self.id,
            started_at=started.isoformat(), provider=self._provider, model=self._settings.model,
            steps=steps,
            final_decision=self._state.decision if status in ("accepted", "escalated")
            else status,
            artifacts=dict(self._state.artifacts), status=status, reason=self._decision_reason,
            ended_at=ended.isoformat(), duration_ms=self._elapsed(), adra_version=ADRA_VERSION,
            contract_version=CONTRACT_VERSION, record_file=self.record_path.name,
            record_sha256=digest, events=len(events), usage=usage,
            sink_errors=dict(self._dispatcher.errors),
            error=None if error is None else {"error_type": error.error_type,
                                              "message": error.message, "node": error.node})


# ---- starting runs -------------------------------------------------------------------------


def start_run_sync(skill: str, intake: dict[str, Any] | None = None, *,
                   settings: Settings | None = None, source: PullRequestSource | None = None,
                   on_event: Sink | Sequence[Sink] | None = None,
                   model: ChatModel | None = None, run_id: str | None = None,
                   start: bool = True) -> RunHandle:
    """Create a run handle (and start it unless ``start=False``).

    Raises:
        ValueError: an unknown skill, a source for a skill that takes none, or an unsafe
            or already used run id (before any handle or record exists).
    """
    handle = RunHandle(skill, intake, settings=settings, source=source, on_event=on_event,
                       model=model, run_id=run_id)
    return handle.start() if start else handle


async def start_run(skill: str, intake: dict[str, Any] | None = None, *,
                    settings: Settings | None = None, source: PullRequestSource | None = None,
                    on_event: Sink | Sequence[Sink] | None = None,
                    model: ChatModel | None = None, run_id: str | None = None,
                    start: bool = True) -> RunHandle:
    """Async form of :func:`start_run_sync`: returns the handle at once; the run executes
    on its own thread, so the event loop is never blocked."""
    return start_run_sync(skill, intake, settings=settings, source=source, on_event=on_event,
                          model=model, run_id=run_id, start=start)


def run_skill(skill: str, intake: dict[str, Any] | None = None, *,
              settings: Settings | None = None, source: PullRequestSource | None = None,
              on_event: Sink | Sequence[Sink] | None = None, model: ChatModel | None = None,
              run_id: str | None = None, timeout: float | None = None) -> RunResult:
    """Run ``skill`` to the end and return its :class:`RunResult` (a failure is a
    result with ``status == "failed"`` and ``error`` set, never an exception)."""
    return start_run_sync(skill, intake, settings=settings, source=source, on_event=on_event,
                          model=model, run_id=run_id).result(timeout)


# ---- the run store ---------------------------------------------------------------------------


def _status_of(events: list[RunEvent]) -> RunStatus | None:
    for ev in reversed(events):
        if ev.type == "run.decided":
            return ev.payload.status
        if ev.type == "run.failed":
            return "failed"
        if ev.type == "run.cancelled":
            return "cancelled"
    return None


class StoredRun:
    """A run re-opened from its record file. Its status comes from the terminal event;
    a record without one belongs to a run that is still executing in this process (its
    live status) or that was interrupted (``failed``, ``interrupted=True``)."""

    def __init__(self, record_path: Path) -> None:
        self.record_path = Path(record_path)
        self.id = self.record_path.stem

    def _live(self) -> RunHandle | None:
        return _LIVE.get(str(self.record_path.resolve()))

    def snapshot(self) -> list[RunEvent]:
        return read_record(self.record_path).events

    @property
    def status(self) -> RunStatus:
        return self.summary.status

    @property
    def summary(self) -> RunSummary:
        contents = read_record(self.record_path)
        events = contents.events
        status = _status_of(events)
        live = self._live()
        interrupted = False
        if status is None:
            if live is not None and not live.done:
                status = live.status
            else:
                status, interrupted = "failed", True
        started = events[0] if events and events[0].type == "run.started" else None
        terminal = events[-1] if events and events[-1].type in TERMINAL_EVENT_TYPES else None
        return RunSummary(
            run_id=self.id, skill=started.payload.skill if started is not None else "",
            status=status, started_at=started.ts if started is not None else None,
            ended_at=terminal.ts if terminal is not None else None, events=len(events),
            sealed=contents.seal is not None, verified=contents.verified,
            interrupted=interrupted, record_file=self.record_path.name)

    def cancel(self) -> RunStatus:
        """Cancel the live run if this process holds it; otherwise a no-op that returns
        the recorded status."""
        live = self._live()
        if live is not None and not live.done:
            return live.cancel()
        return self.status

    async def events(self) -> AsyncIterator[RunEvent]:
        live = self._live()
        if live is not None and not live.done:
            async for event in live.events():
                yield event
            return
        for event in self.snapshot():
            yield event

    async def wait(self, timeout: float | None = None) -> RunResult:
        live = self._live()
        if live is not None:
            return await live.wait(timeout)
        events = self.snapshot()
        status = self.status
        artifacts: dict[str, str] = {}
        error = None
        reason = ""
        for ev in events:
            if ev.type == "run.decided":
                artifacts = {k: v.text for k, v in ev.payload.artifacts.items()}
                reason = ev.payload.reason
            elif ev.type == "run.failed":
                error = ErrorInfo(ev.payload.error_type, ev.payload.message, ev.payload.node)
        decision = {"accepted": "accepted", "escalated": "escalate"}.get(status)
        summary = self.record_path.with_suffix(".json")
        return RunResult(run_id=self.id, status=status, decision=decision,
                         artifacts=artifacts, record_path=self.record_path,
                         summary_path=summary if summary.exists() else None,
                         reason=reason, error=error)


class RunStore:
    """The runs of one directory: start runs there, list them, re-open one by id."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)
        self._handles: dict[str, RunHandle] = {}
        self._lock = threading.Lock()

    def start(self, skill: str, intake: dict[str, Any] | None = None, *,
              settings: Settings | None = None, **kwargs: Any) -> RunHandle:
        """Start a run whose record lives in this store."""
        base = (settings if settings is not None else Settings()).snapshot()
        base.runs_dir = self.root
        handle = start_run_sync(skill, intake, settings=base, start=False, **kwargs)
        self.register(handle)
        return handle.start()

    def register(self, handle: RunHandle) -> None:
        with self._lock:
            self._handles[handle.id] = handle

    def get(self, run_id: str) -> RunHandle | StoredRun:
        """The live handle when this store started the run, else the stored run."""
        with self._lock:
            live = self._handles.get(run_id)
        return live if live is not None else self.open(run_id)

    def open(self, run_id: str) -> StoredRun:
        """Re-open a run from its record (``KeyError`` when there is none)."""
        if not _SAFE_RUN_ID.fullmatch(run_id) or ".." in run_id:
            raise KeyError(run_id)
        path = self.root / f"{run_id}.jsonl"
        if not path.is_file():
            raise KeyError(run_id)
        return StoredRun(path)

    def list(self) -> list[RunSummary]:
        """A summary of every run with a record here, oldest first."""
        if not self.root.is_dir():
            return []
        return [StoredRun(p).summary for p in sorted(self.root.glob("*.jsonl"))]

    # ---- proposals a run recorded, and what a caller did with them ------------------------
    def _decided(self, run_id: str) -> Any:
        for ev in self.open(run_id).snapshot():
            if ev.type == "run.decided":
                return ev.payload
        raise KeyError(f"run {run_id!r} has no decision")

    def drafts(self, run_id: str) -> list[DraftComment]:
        """The draft comments a run proposed (``run.decided.drafts``)."""
        return list(self._decided(run_id).drafts)

    def _posts_path(self, run_id: str) -> Path:
        self.open(run_id)  # validates the id and that the run exists
        return self.root / "posts" / f"{run_id}.jsonl"

    def posts(self, run_id: str) -> list[PostedComment]:
        """What callers posted from a run's drafts, oldest first (the append-only sidecar
        ``posts/<run_id>.jsonl``; the sealed record is never touched)."""
        path = self._posts_path(run_id)
        if not path.is_file():
            return []
        return [PostedComment.model_validate_json(line)
                for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def post_comment(self, run_id: str, draft_id: str, provider: Any) -> PostedComment:
        """Post one draft of a run through ``provider.post_comment`` (the caller's gated
        write) and append what the provider returned to the run's posts sidecar.

        Raises:
            KeyError: an unknown run or draft id.
        """
        draft = next((d for d in self.drafts(run_id) if d.id == draft_id), None)
        if draft is None:
            raise KeyError(f"run {run_id!r} has no draft {draft_id!r}")
        posted = provider.post_comment(draft)
        path = self._posts_path(run_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(posted.model_dump_json() + "\n")
        return posted

    def page_set(self, run_id: str) -> Any:
        """The page set a run proposed (``KeyError`` when none)."""
        page_set = self._decided(run_id).page_set
        if page_set is None:
            raise KeyError(f"run {run_id!r} proposed no page set")
        return page_set

    def compare(self, run_a: str, run_b: str, *, model: ChatModel | None = None,
                settings: Settings | None = None, reference: str = "") -> Any:
        """Compare the artifacts of two stored runs with the judge (I-27); see
        :func:`adra.judge.compare_runs`."""
        from adra.judge import compare_runs

        return compare_runs(self, run_a, run_b, model=model, settings=settings,
                            reference=reference)
