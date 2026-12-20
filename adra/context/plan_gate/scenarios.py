"""The plan-gate scenarios of a corpus folder (``plan_gate.jsonl``).

One :class:`~adra.context.plan_gate.models.GateScenario` per line: a task, its rules, its
standing orders, the agent's typed plan and a scripted trajectory with ground truth per
call. ``scripts/build_context_corpus.py`` writes the file of the bundled synthetic corpus
and lists it, with its SHA-256, in the manifest; :func:`load_scenarios` refuses a file
whose hash does not match.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import ValidationError

from adra.context.corpus import (
    DEFAULT_CORPUS_DIR,
    MANIFEST_FILE,
    CorpusError,
    sha256_bytes,
)
from adra.context.models import CorpusManifest
from adra.context.plan_gate.models import GateScenario

SCENARIOS_FILE = "plan_gate.jsonl"


def load_scenarios(folder: Path | str | None = None) -> tuple[GateScenario, ...]:
    """Load and verify the plan-gate scenarios of a corpus folder (default: bundled)."""
    root = Path(folder) if folder is not None else DEFAULT_CORPUS_DIR
    manifest_path = root / MANIFEST_FILE
    if not manifest_path.is_file():
        raise CorpusError(f"missing manifest file: {MANIFEST_FILE}")
    try:
        manifest = CorpusManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    except ValidationError as exc:
        raise CorpusError(f"{MANIFEST_FILE}: {exc.errors()[0]['msg']}") from exc
    entry = manifest.files.get("plan_gate")
    if entry is None:
        raise CorpusError("the manifest lists no plan-gate scenario file")
    path = root / entry.path
    if not path.is_file():
        raise CorpusError(f"missing plan-gate scenario file: {entry.path}")
    data = path.read_bytes()
    digest = sha256_bytes(data)
    if digest != entry.sha256:
        raise CorpusError(f"{entry.path}: sha256 {digest[:12]} does not match the manifest "
                          f"({entry.sha256[:12]})")
    scenarios = []
    seen: set[str] = set()
    for number, line in enumerate(data.decode("utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            scenario = GateScenario.model_validate_json(line)
        except ValidationError as exc:
            raise CorpusError(f"{entry.path}:{number}: {exc.errors()[0]['msg']}") from exc
        if scenario.id in seen:
            raise CorpusError(f"duplicate scenario id {scenario.id!r}")
        seen.add(scenario.id)
        scenarios.append(scenario)
    if manifest.counts.plan_gate_scenarios not in (None, len(scenarios)):
        raise CorpusError("the manifest scenario count does not match the file")
    return tuple(scenarios)


__all__ = ["SCENARIOS_FILE", "load_scenarios"]
