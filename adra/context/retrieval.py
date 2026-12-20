"""Retrieval components: tokenization, BM25, dense similarity, reciprocal rank fusion and
contextual chunk headers.

- :func:`tokenize`: Unicode NFKD normalization, accent folding (combining marks removed,
  so "ejecucion" and its accented spelling are one token), lower case, runs of ASCII
  letters and digits as tokens (``_``, ``-``, ``.`` and ``/`` split), and the English and
  Spanish stopwords below removed. No stemming and no typo correction: BM25 matches exact
  tokens, so a misspelled word does not match its correct form.
- :class:`BM25Ranker`: BM25 through ``bm25s`` (ADR-0010), Lucene variant,
  ``k1 = 1.5`` and ``b = 0.75`` by default. Only documents with a positive score are
  ranked.
- :func:`dense_ranking`: cosine similarity of L2-normalized vectors from an
  :class:`~adra.context.embeddings.Embedder`, rounded to 6 decimals before ranking so that
  last-digit noise of a float kernel cannot reorder candidates.
- :func:`reciprocal_rank_fusion`: ``RRF(d) = sum over components c of 1 / (k + rank_c(d))``
  with ``k = 60`` (Cormack, Clarke and Buttcher, SIGIR 2009). Ties are broken by the best
  component rank, then by rule id.
- Contextual headers prepended to a unit before indexing and embedding: the offline default
  :func:`metadata_header` (source kind, path, heading trail and scope), or a header written
  by a chat model through the ADRA seam following Anthropic's Contextual Retrieval recipe
  (:class:`HeaderGenerator`), cached by content hash.

Every ranking ends with deterministic tie-breaking by rule id.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from adra.context.embeddings import ContextExtraMissing, require_numpy
from adra.context.models import RuleUnit
from adra.llm import ChatModel, invoke_text
from adra.nodes import Node

RRF_K = 60
BM25_VARIANT = "lucene"
DENSE_DECIMALS = 6
HEADER_PROMPT_VERSION = "contextual-retrieval-2024-09-19"

STOPWORDS_EN = frozenset({
    "a", "about", "above", "after", "again", "against", "all", "am", "an", "and", "any", "are",
    "as", "at", "be", "because", "been", "before", "being", "below", "between", "both", "but",
    "by", "can", "could", "did", "do", "does", "doing", "down", "during", "each", "few", "for",
    "from", "further", "had", "has", "have", "having", "he", "her", "here", "hers", "him",
    "his", "how", "i", "if", "in", "into", "is", "it", "its", "itself", "just", "me", "more",
    "most", "my", "no", "nor", "not", "now", "of", "off", "on", "once", "only", "or", "other",
    "our", "ours", "out", "over", "own", "same", "she", "should", "so", "some", "such", "than",
    "that", "the", "their", "theirs", "them", "then", "there", "these", "they", "this", "those",
    "through", "to", "too", "under", "until", "up", "very", "was", "we", "were", "what", "when",
    "where", "which", "while", "who", "whom", "why", "will", "with", "would", "you", "your",
    "yours", "please",
})

STOPWORDS_ES = frozenset({
    "a", "al", "algo", "algunas", "algunos", "ante", "antes", "como", "con", "contra", "cual",
    "cuando", "de", "del", "desde", "donde", "durante", "e", "el", "ella", "ellas", "ellos",
    "en", "entre", "era", "eran", "es", "esa", "esas", "ese", "eso", "esos", "esta", "estaba",
    "estado", "estan", "estar", "este", "esto", "estos", "fue", "fueron", "ha", "hay", "la",
    "las", "le", "les", "lo", "los", "mas", "me", "mi", "mis", "muy", "ni", "no", "nos", "o",
    "os", "otra", "otro", "para", "pero", "poco", "por", "porque", "que", "quien", "se", "ser",
    "si", "sin", "sobre", "son", "su", "sus", "tambien", "te", "tiene", "todo", "todos", "tu",
    "tus", "un", "una", "uno", "unos", "y", "ya", "yo",
})

STOPWORDS = STOPWORDS_EN | STOPWORDS_ES

_TOKEN = re.compile(r"[a-z0-9]+")


def fold(text: str) -> str:
    """Lower case with accents removed (NFKD, combining marks dropped)."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def tokenize(text: str) -> list[str]:
    """The tokens BM25 indexes and queries with (see the module docstring)."""
    return [t for t in _TOKEN.findall(fold(text)) if t not in STOPWORDS]


def metadata_header(rule: RuleUnit) -> str:
    """The offline contextual header: what the unit is, where it sits, where it applies."""
    trail = " > ".join(rule.heading_trail) if rule.heading_trail else rule.title
    scope = rule.scope
    parts = []
    for label, values in (("workspaces", scope.workspaces), ("repositories", scope.repositories),
                          ("task types", scope.task_types), ("environments", scope.environments),
                          ("actions", scope.action_classes)):
        if values:
            parts.append(f"{label} {', '.join(values)}")
    where = "; ".join(parts) if parts else "applies everywhere"
    pinned = " Pinned hard rule." if rule.pinned else ""
    return f"[{rule.source_kind}] {rule.path}: {trail}. Scope: {where}.{pinned}\n"


def unit_text(rule: RuleUnit, header: str = "") -> str:
    """The text a unit is indexed and embedded with (an optional header, title, body)."""
    return f"{header}{rule.title}\n{rule.body}"


@dataclass(frozen=True)
class ComponentHit:
    rule_id: str
    score: float
    rank: int


def _ranked(scored: Sequence[tuple[str, float]], depth: int | None) -> list[ComponentHit]:
    ordered = sorted(scored, key=lambda item: (-item[1], item[0]))
    if depth is not None:
        ordered = ordered[:depth]
    return [ComponentHit(rule_id, score, rank) for rank, (rule_id, score) in
            enumerate(ordered, start=1)]


class BM25Ranker:
    """BM25 over a fixed list of ``(rule_id, text)`` documents (Lucene variant)."""

    def __init__(self, documents: Sequence[tuple[str, str]], *, k1: float = 1.5,
                 b: float = 0.75) -> None:
        try:
            import bm25s
        except ImportError as exc:
            raise ContextExtraMissing("BM25", "bm25s") from exc
        self.k1, self.b = k1, b
        self.ids = [rule_id for rule_id, _ in documents]
        tokens = [tokenize(text) or ["\u0000empty"] for _, text in documents]
        self._index = None
        if self.ids:
            self._index = bm25s.BM25(k1=k1, b=b, method=BM25_VARIANT)
            self._index.index(tokens, show_progress=False)

    def rank(self, query: str, depth: int | None = None) -> list[ComponentHit]:
        if self._index is None:
            return []
        terms = list(dict.fromkeys(tokenize(query)))  # each query term once (t in q)
        if not terms:
            return []
        scores = self._index.get_scores(terms)
        scored = [(rule_id, round(float(s), DENSE_DECIMALS)) for rule_id, s in
                  zip(self.ids, scores, strict=True) if float(s) > 0.0]
        return _ranked(scored, depth)


def dense_ranking(query: str, documents: Sequence[tuple[str, str]], embedder: Any,
                  depth: int | None = None) -> list[ComponentHit]:
    """Cosine similarity of the query against every document, best first."""
    if not documents:
        return []
    np = require_numpy("dense retrieval")
    doc_vectors = np.asarray(embedder.embed_documents([t for _, t in documents]),
                             dtype="float64")
    query_vector = np.asarray(embedder.embed_queries([query]), dtype="float64")[0]
    scores = doc_vectors @ query_vector
    scored = [(rule_id, round(float(s), DENSE_DECIMALS)) for (rule_id, _), s in
              zip(documents, scores, strict=True)]
    return _ranked(scored, depth)


@dataclass(frozen=True)
class FusedHit:
    rule_id: str
    score: float
    ranks: dict[str, int]


def reciprocal_rank_fusion(rankings: Mapping[str, Sequence[str]], k: int = RRF_K,
                           depth: int | None = None) -> list[FusedHit]:
    """Fuse ranked lists of rule ids: ``sum_c 1 / (k + rank_c)`` over the lists that rank
    a unit (1-based ranks). Ties: best component rank, then rule id."""
    ranks: dict[str, dict[str, int]] = {}
    for component in sorted(rankings):
        for rank, rule_id in enumerate(rankings[component], start=1):
            ranks.setdefault(rule_id, {})[component] = rank
    fused = []
    for rule_id, per in ranks.items():
        score = sum(1.0 / (k + r) for r in sorted(per.values()))
        fused.append(FusedHit(rule_id, round(score, 12), dict(sorted(per.items()))))
    fused.sort(key=lambda h: (-h.score, min(h.ranks.values()), h.rule_id))
    return fused[:depth] if depth is not None else fused


# The prompt of Anthropic's Contextual Retrieval recipe (2024-09-19), with the document and
# the chunk substituted.
HEADER_PROMPT = """<document>
{document}
</document>
Here is the chunk we want to situate within the whole document
<chunk>
{chunk}
</chunk>
Please give a short succinct context to situate this chunk within the overall document for \
the purposes of improving search retrieval of the chunk. Answer only with the succinct context \
and nothing else."""

HEADER_SYSTEM = "You write short retrieval contexts for rule units of an engineering rule corpus."
HEADER_DOCUMENT_CHARS = 24000


class HeaderGenerator:
    """Contextual headers written by a chat model through the ADRA seam (``invoke_text``,
    node ``document``), cached by the SHA-256 of prompt version, model id, document and
    chunk: in memory, and as one JSON file per hash under ``cache_dir`` when set."""

    def __init__(self, model: ChatModel, cache: dict[str, str] | None = None,
                 cache_dir: Path | None = None) -> None:
        self.model = model
        self.model_id = getattr(model, "model_id", "") or type(model).__name__
        self.cache = cache if cache is not None else {}
        self.cache_dir = cache_dir
        self.calls = 0

    def _key(self, document: str, chunk: str) -> str:
        sep = "\n\u0000"
        material = f"{HEADER_PROMPT_VERSION}{sep}{self.model_id}{sep}{document}{sep}{chunk}"
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    def header(self, rule: RuleUnit, document: str) -> str:
        chunk = unit_text(rule)
        key = self._key(document, chunk)
        if key in self.cache:
            return self.cache[key]
        path = self.cache_dir / f"{key}.json" if self.cache_dir is not None else None
        if path is not None and path.is_file():
            text = json.loads(path.read_text(encoding="utf-8"))["header"]
        else:
            prompt = HEADER_PROMPT.format(document=document[:HEADER_DOCUMENT_CHARS], chunk=chunk)
            text = " ".join(invoke_text(self.model, HEADER_SYSTEM, prompt,
                                        Node.DOCUMENT).split())
            self.calls += 1
            if path is not None:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps({"header": text, "model": self.model_id,
                                            "rule_id": rule.id}, ensure_ascii=False),
                                encoding="utf-8")
        text = f"{text}\n"
        self.cache[key] = text
        return text


def documents_by_path(rules: Sequence[RuleUnit]) -> dict[str, str]:
    """The source document of each path: its units' texts in id order (what the header
    generator sees as the whole document)."""
    grouped: dict[str, list[RuleUnit]] = {}
    for rule in rules:
        grouped.setdefault(rule.path, []).append(rule)
    return {path: "\n\n".join(unit_text(r) for r in sorted(units, key=lambda r: r.id))
            for path, units in grouped.items()}


__all__ = [
    "BM25_VARIANT",
    "HEADER_PROMPT",
    "RRF_K",
    "STOPWORDS",
    "BM25Ranker",
    "ComponentHit",
    "FusedHit",
    "HeaderGenerator",
    "dense_ranking",
    "documents_by_path",
    "fold",
    "metadata_header",
    "reciprocal_rank_fusion",
    "tokenize",
    "unit_text",
]
