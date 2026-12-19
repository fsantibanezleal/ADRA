"""The hashed corpus files keep LF on every checkout, so their sha256 holds on Windows clones too."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CORPUS = ROOT / "adra" / "data" / "context_corpus"


def _attributes() -> list[str]:
    path = ROOT / ".gitattributes"
    assert path.is_file(), ".gitattributes is missing"
    return [line.split() for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")]


def test_hashed_corpus_files_pin_lf() -> None:
    rules = {fields[0]: fields[1:] for fields in _attributes()}
    for pattern in ("adra/data/context_corpus/*.jsonl", "adra/data/context_corpus/manifest.json"):
        assert "eol=lf" in rules.get(pattern, []), f"{pattern} does not pin eol=lf"


def test_corpus_files_on_disk_have_no_crlf() -> None:
    for path in sorted(CORPUS.glob("*.jsonl")):
        assert b"\r\n" not in path.read_bytes(), f"{path.name} has CRLF line endings"
