"""The ``adra-run`` contract, version 1.2.0: typed run events, run status, record lines,
the run summary, and the run handle protocol.

1.1.0 is additive over 1.0.0 (every 1.0.0 event still validates): a finding carries its
``impact``; ``critic.verdict`` carries the ``filtered`` findings (dropped, downgraded, or
a refused filter request, each with its reason and origin); ``run.started`` carries the
run's ``rules`` provenance (packs and every pack-supplied item) and the ``skill_origin``.

1.2.0 is additive over 1.1.0 (every 1.1.0 event still validates): a finding may carry its
content ``fingerprint``; ``run.decided`` carries the run's final ``findings``, the
``drafts`` it proposes (never posted by the run), the ``re_review`` buckets when the run
re-reviewed a prior run, and the ``page_set`` it proposes (never published by the run).

A run event is an immutable record with the run id, a per-run sequence number that
starts at 1 and has no gaps, a timezone-aware UTC timestamp, a ``type`` and a typed
payload. Every run emits exactly one terminal event (``run.decided``, ``run.failed`` or
``run.cancelled``), always the last one. The same events are the lines of the run's
record file (JSON Lines), followed by optional ``record.note`` lines (sink failures)
and one closing ``record.seal`` line that carries the SHA-256 of every byte before it.

The JSON Schema of this module is exported to ``docs/contracts/adra-run.schema.json``
by ``scripts/export_run_schema.py`` (``--check`` fails when the file is stale). Every
model forbids unknown fields and is frozen.
"""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal, Protocol, runtime_checkable

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    field_validator,
)

from adra.connectors.base import DraftComment, ReReview
from adra.publish import PageSet

CONTRACT_NAME = "adra-run"
CONTRACT_VERSION = "1.2.0"
SCHEMA_ID = ("https://github.com/fsantibanezleal/ADRA/blob/develop/docs/contracts/"
             "adra-run.schema.json")

RunStatus = Literal["queued", "running", "accepted", "escalated", "failed", "cancelled"]
RUN_STATUSES: tuple[str, ...] = (
    "queued", "running", "accepted", "escalated", "failed", "cancelled")
TERMINAL_STATUSES: frozenset[str] = frozenset({"accepted", "escalated", "failed", "cancelled"})

EventType = Literal[
    "run.started", "node.started", "node.finished", "tool.result", "model.call",
    "critic.verdict", "revise", "run.decided", "run.failed", "run.cancelled",
]
EVENT_TYPES: tuple[str, ...] = (
    "run.started", "node.started", "node.finished", "tool.result", "model.call",
    "critic.verdict", "revise", "run.decided", "run.failed", "run.cancelled",
)
TERMINAL_EVENT_TYPES: frozenset[str] = frozenset({"run.decided", "run.failed", "run.cancelled"})

NodeName = Literal["intake", "plan", "ground", "generate", "critic", "revise", "finalize"]
SeverityName = Literal["blocker", "major", "minor", "nit"]

_SHA256 = r"^[0-9a-f]{64}$"


def utc_now() -> datetime:
    """The current time as a timezone-aware UTC datetime."""
    return datetime.now(UTC)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _require_utc(value: datetime) -> datetime:
    if value.utcoffset() != timedelta(0):
        raise ValueError("timestamps must be UTC (offset +00:00)")
    return value


class TextBlob(_Model):
    """A text kept in full up to a size limit; past it, a prefix plus the full length
    (characters) and the SHA-256 of the full UTF-8 text."""

    text: str
    length: int = Field(ge=0)
    sha256: str = Field(pattern=_SHA256)
    truncated: bool

    @classmethod
    def of(cls, text: object, limit: int) -> TextBlob:
        value = str(text)
        digest = hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()
        if 0 <= limit < len(value):
            return cls(text=value[:limit], length=len(value), sha256=digest, truncated=True)
        return cls(text=value, length=len(value), sha256=digest, truncated=False)


class FindingRecord(_Model):
    """One finding as carried by events: severity, rubric id and evidence."""

    severity: SeverityName
    category: str
    rubric_id: str = ""
    message: str
    location: str = ""
    evidence: str = ""
    suggested_fix: str = ""
    source: str = ""
    impact: str = ""
    fingerprint: str = ""


class FilteredFindingRecord(_Model):
    """A finding the filter stage acted on (since 1.1.0): ``drop`` (no longer in the
    verdict), ``downgrade`` (kept at ``new_severity``) or ``refused`` (a filter request
    the engine refused, such as an intent declaration aimed at a deterministic blocker;
    the finding stays in the verdict)."""

    finding: FindingRecord
    action: Literal["drop", "downgrade", "refused"]
    reason: str
    origin: str
    original_severity: SeverityName
    new_severity: SeverityName | None = None


class Usage(_Model):
    """Token usage of one model call, when the provider reports it."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    requests: int | None = None


# --- payloads ---------------------------------------------------------------------------


class RunStartedPayload(_Model):
    skill: str
    provider: str
    model: str
    models: dict[str, str]
    adra_version: str
    contract_version: str
    settings: dict[str, Any]
    intake: TextBlob
    source: dict[str, Any] | None = None
    rules: dict[str, Any] | None = None
    skill_origin: str | None = None


class NodeStartedPayload(_Model):
    node: NodeName
    round: int = Field(default=0, ge=0)


class NodeFinishedPayload(_Model):
    node: NodeName
    round: int = Field(default=0, ge=0)
    outcome: Literal["ok", "failed", "cancelled"]
    duration_ms: float = Field(ge=0)
    detail: dict[str, Any] = Field(default_factory=dict)


class ToolResultPayload(_Model):
    name: str
    tool: str
    ran: bool
    reason: str = ""
    command: list[str] | None = None
    exit_code: int | None = None
    duration_ms: float = Field(ge=0)
    timed_out: bool = False
    output: TextBlob | None = None
    findings: list[FindingRecord] = Field(default_factory=list)
    data: dict[str, Any] = Field(default_factory=dict)


class ModelCallPayload(_Model):
    node: str
    model: str
    duration_ms: float = Field(ge=0)
    system: TextBlob
    user: TextBlob
    response: TextBlob | None = None
    usage: Usage | None = None
    error: str | None = None


class CriticVerdictPayload(_Model):
    round: int = Field(ge=0)
    clean: bool
    grounding_only: bool
    blocking: list[FindingRecord]
    advisories: list[FindingRecord] = Field(default_factory=list)
    attacks_tried: list[str] = Field(default_factory=list)
    notes: str = ""
    filtered: list[FilteredFindingRecord] = Field(default_factory=list)


class RevisePayload(_Model):
    round: int = Field(ge=1)
    mode: Literal["model", "deterministic", "custom"]
    unresolved: list[str] = Field(default_factory=list)
    draft: TextBlob


class RunDecidedPayload(_Model):
    status: Literal["accepted", "escalated"]
    reason: str
    rounds: int = Field(ge=0)
    critic_passes: int = Field(ge=0)
    duration_ms: float = Field(ge=0)
    artifacts: dict[str, TextBlob] = Field(default_factory=dict)
    findings: list[FindingRecord] = Field(default_factory=list)
    drafts: list[DraftComment] = Field(default_factory=list)
    re_review: ReReview | None = None
    page_set: PageSet | None = None


class RunFailedPayload(_Model):
    error_type: str
    message: str
    node: NodeName | None = None
    duration_ms: float = Field(ge=0)


class RunCancelledPayload(_Model):
    node: NodeName | None = None
    phase: Literal["queued", "running"]
    duration_ms: float = Field(ge=0)


# --- events -----------------------------------------------------------------------------


class _Event(_Model):
    run_id: str = Field(min_length=1)
    seq: int = Field(ge=1)
    ts: AwareDatetime

    @field_validator("ts")
    @classmethod
    def ts_is_utc(cls, value: datetime) -> datetime:
        return _require_utc(value)


class RunStartedEvent(_Event):
    type: Literal["run.started"]
    payload: RunStartedPayload


class NodeStartedEvent(_Event):
    type: Literal["node.started"]
    payload: NodeStartedPayload


class NodeFinishedEvent(_Event):
    type: Literal["node.finished"]
    payload: NodeFinishedPayload


class ToolResultEvent(_Event):
    type: Literal["tool.result"]
    payload: ToolResultPayload


class ModelCallEvent(_Event):
    type: Literal["model.call"]
    payload: ModelCallPayload


class CriticVerdictEvent(_Event):
    type: Literal["critic.verdict"]
    payload: CriticVerdictPayload


class ReviseEvent(_Event):
    type: Literal["revise"]
    payload: RevisePayload


class RunDecidedEvent(_Event):
    type: Literal["run.decided"]
    payload: RunDecidedPayload


class RunFailedEvent(_Event):
    type: Literal["run.failed"]
    payload: RunFailedPayload


class RunCancelledEvent(_Event):
    type: Literal["run.cancelled"]
    payload: RunCancelledPayload


RunEvent = Annotated[
    RunStartedEvent | NodeStartedEvent | NodeFinishedEvent | ToolResultEvent
    | ModelCallEvent | CriticVerdictEvent | ReviseEvent | RunDecidedEvent
    | RunFailedEvent | RunCancelledEvent,
    Field(discriminator="type"),
]


# --- record lines -----------------------------------------------------------------------


class RecordNote(_Model):
    """A record line outside the event stream: a sink that raised (recorded once per
    sink) or sinks that had not drained when the record was sealed."""

    type: Literal["record.note"]
    ts: AwareDatetime
    kind: Literal["sink_error", "sink_timeout"]
    sink: str
    message: str
    after_seq: int = Field(ge=0)

    @field_validator("ts")
    @classmethod
    def ts_is_utc(cls, value: datetime) -> datetime:
        return _require_utc(value)


class RecordSeal(_Model):
    """The closing record line: the event count and the SHA-256 of every byte before it."""

    type: Literal["record.seal"]
    ts: AwareDatetime
    events: int = Field(ge=0)
    sha256: str = Field(pattern=_SHA256)

    @field_validator("ts")
    @classmethod
    def ts_is_utc(cls, value: datetime) -> datetime:
        return _require_utc(value)


RecordLine = Annotated[
    RunStartedEvent | NodeStartedEvent | NodeFinishedEvent | ToolResultEvent
    | ModelCallEvent | CriticVerdictEvent | ReviseEvent | RunDecidedEvent
    | RunFailedEvent | RunCancelledEvent | RecordNote | RecordSeal,
    Field(discriminator="type"),
]


class RunSummary(_Model):
    """What a run store reports about one run, read from its record."""

    run_id: str
    skill: str
    status: RunStatus
    started_at: AwareDatetime | None = None
    ended_at: AwareDatetime | None = None
    events: int = Field(ge=0)
    sealed: bool
    verified: bool | None = None
    interrupted: bool = False
    record_file: str


RUN_EVENT_ADAPTER: TypeAdapter[RunEvent] = TypeAdapter(RunEvent)
RECORD_LINE_ADAPTER: TypeAdapter[RecordLine] = TypeAdapter(RecordLine)


def parse_event(data: dict[str, Any] | str | bytes) -> RunEvent:
    """Validate one event from a dict or JSON text."""
    if isinstance(data, (str, bytes)):
        return RUN_EVENT_ADAPTER.validate_json(data)
    return RUN_EVENT_ADAPTER.validate_python(data)


def parse_record_line(text: str | bytes) -> RecordLine:
    """Validate one record line (an event, a note or the seal) from JSON text."""
    return RECORD_LINE_ADAPTER.validate_json(text)


def make_event(event_type: str, *, run_id: str, seq: int, payload: BaseModel | dict[str, Any],
               ts: datetime | None = None) -> RunEvent:
    """Build and validate one event."""
    if isinstance(payload, BaseModel):
        payload = payload.model_dump()
    return RUN_EVENT_ADAPTER.validate_python({
        "type": event_type, "run_id": run_id, "seq": seq, "ts": ts or utc_now(),
        "payload": payload,
    })


def run_schema() -> dict[str, Any]:
    """The JSON Schema (draft 2020-12) of the contract. The root validates one run event;
    ``$defs`` also holds ``RecordLine``, ``RunSummary`` and ``RunStatus``."""
    template = "#/$defs/{model}"
    root = RUN_EVENT_ADAPTER.json_schema(ref_template=template)
    defs: dict[str, Any] = dict(root.pop("$defs", {}))
    defs["RunEvent"] = root
    for name, adapter in (("RecordLine", RECORD_LINE_ADAPTER),
                          ("RunSummary", TypeAdapter(RunSummary)),
                          ("RunStatus", TypeAdapter(RunStatus))):
        sub = adapter.json_schema(ref_template=template)
        defs.update(sub.pop("$defs", {}))
        if name != "RunSummary":
            defs[name] = sub
        else:
            defs.setdefault(name, sub)
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": SCHEMA_ID,
        "title": CONTRACT_NAME,
        "description": (
            "ADRA run events (contract adra-run). The root validates one run event; "
            "$defs/RecordLine validates one line of a run record file; "
            "$defs/RunSummary is what a run store reports per run."),
        "x-contract": {"name": CONTRACT_NAME, "version": CONTRACT_VERSION,
                       "owner": "adra/events.py"},
        "$ref": "#/$defs/RunEvent",
        "$defs": dict(sorted(defs.items())),
    }


@runtime_checkable
class RunHandleProtocol(Protocol):
    """What every run handle offers: a live run (:class:`adra.run.RunHandle`) or a run
    re-opened from its record (:class:`adra.run.StoredRun`). ``wait`` returns an
    :class:`adra.run.RunResult`."""

    @property
    def id(self) -> str: ...

    @property
    def status(self) -> RunStatus: ...

    @property
    def record_path(self) -> Path: ...

    def cancel(self) -> RunStatus: ...

    async def wait(self, timeout: float | None = None) -> Any: ...

    def events(self) -> AsyncIterator[RunEvent]: ...
