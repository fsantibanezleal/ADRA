"""Corpus folders of the ``adra-context`` contract and their loader.

A corpus folder holds ``rules.jsonl`` (one :class:`~adra.context.models.RuleUnit` per
line), ``tasks.jsonl`` (one :class:`~adra.context.models.ContextTask` per line, the ground
truth of an evaluation) and ``manifest.json`` (:class:`~adra.context.models.CorpusManifest`).
:func:`load_corpus` validates every line, checks both file hashes and the combined hash
against the manifest, and checks that every applicable rule of a task exists and was created
at or before the task. The bundled synthetic corpus lives in ``adra/data/context_corpus``.

A folder of rules only (``rules.jsonl`` without tasks or manifest) loads with
:func:`load_rules`, for selection on your own corpus.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from pydantic import ValidationError

from adra.context.models import ContextTask, CorpusManifest, CorpusRef, RuleUnit

DEFAULT_CORPUS_DIR = Path(__file__).resolve().parent.parent / "data" / "context_corpus"
RULES_FILE = "rules.jsonl"
TASKS_FILE = "tasks.jsonl"
MANIFEST_FILE = "manifest.json"


class CorpusError(ValueError):
    """A corpus folder that is missing a file, fails validation or does not match its hashes."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def combined_sha256(rules_sha: str, tasks_sha: str) -> str:
    """The manifest hash: SHA-256 of the two file hashes joined by a newline, rules first."""
    return sha256_bytes(f"{rules_sha}\n{tasks_sha}".encode("ascii"))


@dataclass(frozen=True)
class Corpus:
    """A loaded corpus: rules, tasks and the manifest (``None`` for a rules-only folder)."""

    rules: tuple[RuleUnit, ...]
    tasks: tuple[ContextTask, ...] = ()
    manifest: CorpusManifest | None = None
    _index: dict[str, RuleUnit] = field(default_factory=dict, repr=False, compare=False)

    def rule_index(self) -> dict[str, RuleUnit]:
        if not self._index:
            self._index.update({r.id: r for r in self.rules})
        return self._index

    def rules_as_of(self, when: datetime) -> tuple[RuleUnit, ...]:
        """The corpus as it stood at ``when``: the rules created at or before it."""
        return tuple(r for r in self.rules if r.created <= when)

    def ref(self) -> CorpusRef | None:
        if self.manifest is None:
            return None
        return CorpusRef(name=self.manifest.name, version=self.manifest.version,
                         sha256=self.manifest.sha256, rules=len(self.rules))


def _read_lines(path: Path, model, label: str) -> list:
    if not path.is_file():
        raise CorpusError(f"missing {label} file: {path.name}")
    items = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            items.append(model.model_validate_json(line))
        except ValidationError as exc:
            raise CorpusError(f"{path.name}:{number}: {exc.errors()[0]['msg']}") from exc
    return items


def _unique(ids: Iterable[str], label: str) -> None:
    seen: set[str] = set()
    for item in ids:
        if item in seen:
            raise CorpusError(f"duplicate {label} id {item!r}")
        seen.add(item)


def load_rules(folder: Path | str) -> Corpus:
    """A rules-only corpus from ``<folder>/rules.jsonl`` (no hashes checked)."""
    rules = _read_lines(Path(folder) / RULES_FILE, RuleUnit, "rules")
    _unique((r.id for r in rules), "rule")
    return Corpus(rules=tuple(rules))


def load_corpus(folder: Path | str | None = None) -> Corpus:
    """Load and verify a corpus folder (the bundled synthetic corpus by default)."""
    root = Path(folder) if folder is not None else DEFAULT_CORPUS_DIR
    manifest_path = root / MANIFEST_FILE
    if not manifest_path.is_file():
        raise CorpusError(f"missing manifest file: {manifest_path.name}")
    try:
        manifest = CorpusManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    except ValidationError as exc:
        raise CorpusError(f"{MANIFEST_FILE}: {exc.errors()[0]['msg']}") from exc
    hashes: dict[str, str] = {}
    for key, name in (("rules", RULES_FILE), ("tasks", TASKS_FILE)):
        path = root / name
        if not path.is_file():
            raise CorpusError(f"missing {key} file: {name}")
        digest = sha256_bytes(path.read_bytes())
        if digest != manifest.files[key].sha256:
            raise CorpusError(f"{name}: sha256 {digest[:12]} does not match the manifest "
                              f"({manifest.files[key].sha256[:12]})")
        hashes[key] = digest
    if combined_sha256(hashes["rules"], hashes["tasks"]) != manifest.sha256:
        raise CorpusError("the manifest sha256 does not match its file hashes")
    rules = _read_lines(root / RULES_FILE, RuleUnit, "rules")
    tasks = _read_lines(root / TASKS_FILE, ContextTask, "tasks")
    _unique((r.id for r in rules), "rule")
    _unique((t.id for t in tasks), "task")
    corpus = Corpus(rules=tuple(rules), tasks=tuple(tasks), manifest=manifest)
    index = corpus.rule_index()
    for task in tasks:
        for item in (*task.applicable, *(_Ref(d) for d in task.distractors)):
            unit = index.get(item.rule_id)
            if unit is None:
                raise CorpusError(f"task {task.id}: unknown rule {item.rule_id!r}")
            if unit.created > task.timestamp and not isinstance(item, _Ref):
                raise CorpusError(f"task {task.id}: rule {item.rule_id!r} is applicable "
                                  "before it exists")
    if manifest.counts.rules != len(rules) or manifest.counts.tasks != len(tasks):
        raise CorpusError("the manifest counts do not match the files")
    return corpus


@dataclass(frozen=True)
class _Ref:
    rule_id: str


def as_rules(corpus: Corpus | Sequence[RuleUnit]) -> tuple[RuleUnit, ...]:
    return corpus.rules if isinstance(corpus, Corpus) else tuple(corpus)


__all__ = [
    "DEFAULT_CORPUS_DIR",
    "Corpus",
    "CorpusError",
    "as_rules",
    "combined_sha256",
    "load_corpus",
    "load_rules",
    "sha256_bytes",
]
