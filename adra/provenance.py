"""Provenance: the run record (deep change history, evidence layer).

Each run writes two files under ``runs_dir``:

- ``<run_id>.jsonl``, the record of truth, written incrementally: every run event is
  appended, flushed and synced to disk as it happens, so a crash keeps every event up to
  the crash. Notes about sinks that raised follow as ``record.note`` lines, and the last
  line is a ``record.seal`` with the SHA-256 of every byte before it (contract
  ``adra-run``, :mod:`adra.events`).
- ``<run_id>.json``, the summary written when the run ends (:class:`RunRecord`): status,
  timings, per-node steps, artifacts, token usage and the record hash. The ``document``
  skill and earlier consumers read this file.

Reference: lineage (the journey) + provenance (origin / who / how / when) joined with
git for code/config, per current ML-governance practice (W3C PROV; see refs/).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from adra.events import (
    CONTRACT_VERSION,
    RecordNote,
    RecordSeal,
    RunEvent,
    parse_record_line,
    utc_now,
)


def new_run_id() -> str:
    """``YYYYmmdd-HHMMSS-<10 hex>`` in UTC: sortable by start time and unique."""
    return utc_now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:10]


def _default(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    if isinstance(value, (set, frozenset, tuple)):
        return list(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def jsonable(value: Any) -> Any:
    """A JSON-native copy of ``value`` (models, paths, enums and dataclasses converted;
    a secret value renders masked, never in clear)."""
    return json.loads(json.dumps(value, default=_default, ensure_ascii=False))


class RecordWriter:
    """Appends record lines to ``<run_id>.jsonl`` with a flush and an fsync per line and
    keeps a running SHA-256 of every byte written, for the closing seal."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._fh = None
        self._hash = hashlib.sha256()
        self._lock = threading.Lock()
        self._sealed = False

    @property
    def sealed(self) -> bool:
        return self._sealed

    def _write(self, data: bytes) -> None:
        if self._fh is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = open(self.path, "xb")  # noqa: SIM115 - held open across appends
        self._fh.write(data)
        self._fh.flush()
        os.fsync(self._fh.fileno())

    def append(self, line_json: str) -> bool:
        """Append one JSON line; returns False (and writes nothing) once sealed."""
        data = (line_json + "\n").encode("utf-8")
        with self._lock:
            if self._sealed:
                return False
            self._write(data)
            self._hash.update(data)
            return True

    def seal(self, events: int) -> str:
        """Write the closing seal line and close the file; returns the record hash."""
        with self._lock:
            digest = self._hash.hexdigest()
            if self._sealed:
                return digest
            seal = RecordSeal(type="record.seal", ts=utc_now(), events=events, sha256=digest)
            self._write((seal.model_dump_json() + "\n").encode("utf-8"))
            self._sealed = True
            if self._fh is not None:
                self._fh.close()
                self._fh = None
            return digest


@dataclass
class RecordContents:
    """A record file read back: its events, notes, seal and whether the hash verifies."""

    events: list[RunEvent]
    notes: list[RecordNote]
    seal: RecordSeal | None
    verified: bool | None
    partial_tail: bool = False


def read_record(path: Path) -> RecordContents:
    """Parse a record file. A torn last line (a crash during a write) is ignored and
    reported as ``partial_tail``; the seal hash is recomputed over the bytes before it."""
    raw = path.read_bytes()
    events: list[RunEvent] = []
    notes: list[RecordNote] = []
    seal: RecordSeal | None = None
    seal_offset = 0
    partial = False
    offset = 0
    lines = raw.splitlines(keepends=True)
    for index, line in enumerate(lines):
        start, offset = offset, offset + len(line)
        if not line.strip():
            continue
        try:
            item = parse_record_line(line.strip())
        except ValidationError:
            if index == len(lines) - 1 and not line.endswith(b"\n"):
                partial = True
                break
            raise
        if isinstance(item, RecordSeal):
            seal, seal_offset = item, start
        elif isinstance(item, RecordNote):
            notes.append(item)
        else:
            events.append(item)
    verified = None
    if seal is not None:
        verified = hashlib.sha256(raw[:seal_offset]).hexdigest() == seal.sha256
    return RecordContents(events, notes, seal, verified, partial)


@dataclass
class RunRecord:
    """The run summary (``<run_id>.json``): the earlier record format, now written when
    the run ends and enriched with status, timings, usage and the record hash."""

    skill: str
    intake: dict[str, Any]
    run_id: str = field(default_factory=new_run_id)
    started_at: str = field(default_factory=lambda: utc_now().isoformat())
    provider: str = "mock"
    model: str = ""
    steps: list[dict[str, Any]] = field(default_factory=list)
    final_decision: str = "pending"
    artifacts: dict[str, str] = field(default_factory=dict)
    status: str = "queued"
    reason: str = ""
    ended_at: str | None = None
    duration_ms: float | None = None
    adra_version: str = ""
    contract_version: str = CONTRACT_VERSION
    record_file: str = ""
    record_sha256: str | None = None
    events: int = 0
    usage: dict[str, int] = field(default_factory=dict)
    sink_errors: dict[str, int] = field(default_factory=dict)
    error: dict[str, Any] | None = None

    def event(self, node: str, kind: str, payload: dict[str, Any] | None = None) -> None:
        """Append one step (kept for callers that build a record by hand)."""
        self.steps.append({"t": utc_now().isoformat(), "node": node, "kind": kind,
                           "payload": payload or {}})

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "skill": self.skill,
            "status": self.status,
            "reason": self.reason,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "duration_ms": self.duration_ms,
            "provider": self.provider,
            "model": self.model,
            "adra_version": self.adra_version,
            "contract_version": self.contract_version,
            "intake": self.intake,
            "steps": self.steps,
            "final_decision": self.final_decision,
            "artifacts": self.artifacts,
            "usage": self.usage,
            "sink_errors": self.sink_errors,
            "error": self.error,
            "events": self.events,
            "record_file": self.record_file,
            "record_sha256": self.record_sha256,
        }

    def write(self, runs_dir: Path) -> Path:
        runs_dir.mkdir(parents=True, exist_ok=True)
        path = runs_dir / f"{self.run_id}.json"
        path.write_text(json.dumps(jsonable(self.to_dict()), indent=2, ensure_ascii=True),
                        encoding="utf-8")
        return path

    def summary(self) -> str:
        """One-line human summary for CLIs."""
        critics = [s for s in self.steps if s["kind"] == "critic"]
        last = critics[-1]["payload"] if critics else {}
        clean = last.get("clean")
        return (
            f"run {self.run_id} | skill={self.skill} | decision={self.final_decision} "
            f"| critic_passes={len(critics)} | last_clean={clean}"
        )
