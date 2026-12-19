"""Listwise reranking with sliding windows, after RankGPT (Sun et al., "Is ChatGPT Good at
Search? Investigating Large Language Models as Re-Ranking Agents", EMNLP 2023, pp.
14918-14937, DOI 10.18653/v1/2023.emnlp-main.923; reference code
https://github.com/sunnweiwei/RankGPT).

Procedure, as in the reference implementation:

1. The candidates ``[rank_start, rank_end)`` are reranked by windows of ``window`` passages
   (default 20), starting at the bottom (``rank_end - window``) and moving up by ``step``
   (default 10), so a relevant passage found low can climb through overlapping windows.
   The reference loop stops when the window start falls below the top; when ``rank_end -
   window`` is not a multiple of ``step`` that leaves the top positions out of every
   window, so here a last window is clamped to start at the top. A list shorter than the
   window is one window.
2. Each window is one call: the passages are numbered ``[1]`` to ``[n]`` (each cut to 300
   words) and the model is asked for the identifiers in descending relevance, ``[] > []``.
   The reference sends one chat message per passage; ADRA's seam carries one system and one
   user turn, so the same instructions and passages are sent as one user turn.
3. The response is parsed by the published rule (``clean_response``, ``remove_duplicate``,
   ``receive_permutation``): every non-digit becomes a space, the numbers become 0-based
   indices, duplicates are removed keeping the first, indices outside the window are
   dropped, and the missing indices are appended in their original order.

The parse of every window is recorded: ``valid`` (a permutation as given), ``repaired``
(the published rule changed it; with ``on_invalid="reject"`` a repair is refused and the
window keeps its input order) or ``rejected`` (no usable identifier; the window keeps its
input order). A model answer is never trusted silently. The model is called only through
:func:`adra.llm.invoke_text` (node ``judge``), so inside a run every call is a
``model.call`` event.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Literal

from adra.llm import ChatModel, invoke_text
from adra.nodes import Node

DEFAULT_WINDOW = 20
DEFAULT_STEP = 10
PASSAGE_WORDS = 300

RANKGPT_SYSTEM = ("You are RankGPT, an intelligent assistant that can rank passages based "
                  "on their relevancy to the query.")
PREFIX = ("I will provide you with {num} passages, each indicated by number identifier []. "
          "\nRank the passages based on their relevance to query: {query}.")
POST = ("Search Query: {query}. \nRank the {num} passages above based on their relevance to "
        "the search query. The passages should be listed in descending order using "
        "identifiers. The most relevant passages should be listed first. The output format "
        "should be [] > [], e.g., [1] > [2]. Only response the ranking results, do not say "
        "any word or explain.")

ParseStatus = Literal["valid", "repaired", "rejected"]


@dataclass(frozen=True)
class PermutationParse:
    order: tuple[int, ...]
    status: ParseStatus
    duplicates: int = 0
    out_of_range: int = 0
    missing: int = 0


def parse_permutation(response: str, n: int,
                      on_invalid: Literal["repair", "reject"] = "repair") -> PermutationParse:
    """Parse a ``[] > []`` answer for a window of ``n`` passages (published repair rule)."""
    identity = tuple(range(n))
    cleaned = "".join(ch if ch.isdigit() else " " for ch in response).strip()
    numbers = [int(x) - 1 for x in cleaned.split()]
    unique: list[int] = []
    for value in numbers:
        if value not in unique:
            unique.append(value)
    duplicates = len(numbers) - len(unique)
    in_range = [v for v in unique if 0 <= v < n]
    out_of_range = len(unique) - len(in_range)
    missing = [v for v in identity if v not in in_range]
    if not in_range:
        return PermutationParse(identity, "rejected", duplicates, out_of_range, len(missing))
    order = tuple(in_range + missing)
    if not (duplicates or out_of_range or missing):
        return PermutationParse(order, "valid")
    if on_invalid == "reject":
        return PermutationParse(identity, "rejected", duplicates, out_of_range, len(missing))
    return PermutationParse(order, "repaired", duplicates, out_of_range, len(missing))


def window_positions(depth: int, window: int = DEFAULT_WINDOW,
                     step: int = DEFAULT_STEP) -> list[tuple[int, int]]:
    """The ``(start, end)`` windows over ``depth`` candidates, bottom first."""
    if depth <= 0:
        return []
    if depth <= window:
        return [(0, depth)]
    windows: list[tuple[int, int]] = []
    end, start = depth, depth - window
    while start >= 0:
        windows.append((start, end))
        end, start = end - step, start - step
    if windows[-1][0] > 0:
        windows.append((0, min(window, depth)))
    return windows


def _passage(text: str) -> str:
    words = text.split()
    return " ".join(words[:PASSAGE_WORDS])


def window_prompt(query: str, passages: Sequence[str]) -> str:
    num = len(passages)
    lines = [PREFIX.format(num=num, query=query), ""]
    lines += [f"[{i}] {_passage(text)}" for i, text in enumerate(passages, start=1)]
    lines += ["", POST.format(query=query, num=num)]
    return "\n".join(lines)


@dataclass(frozen=True)
class WindowRecord:
    start: int
    end: int
    status: ParseStatus
    duplicates: int
    out_of_range: int
    missing: int


@dataclass
class RerankOutcome:
    order: tuple[str, ...]
    windows: list[WindowRecord] = field(default_factory=list)
    calls: int = 0
    repaired: int = 0
    rejected: int = 0

    def record(self) -> dict:
        return {"calls": self.calls, "repaired": self.repaired, "rejected": self.rejected,
                "windows": [asdict(w) for w in self.windows]}


def sliding_window_rerank(model: ChatModel, query: str, passages: Sequence[tuple[str, str]],
                          *, window: int = DEFAULT_WINDOW, step: int = DEFAULT_STEP,
                          on_invalid: Literal["repair", "reject"] = "repair") -> RerankOutcome:
    """Rerank ``(rule_id, text)`` passages with RankGPT's sliding windows."""
    items = list(passages)
    outcome = RerankOutcome(order=())
    for start, end in window_positions(len(items), window, step):
        chunk = items[start:end]
        response = invoke_text(model, RANKGPT_SYSTEM, window_prompt(query, [t for _, t in chunk]),
                               Node.JUDGE)
        parsed = parse_permutation(response, len(chunk), on_invalid)
        outcome.calls += 1
        outcome.repaired += parsed.status == "repaired"
        outcome.rejected += parsed.status == "rejected"
        outcome.windows.append(WindowRecord(start, end, parsed.status, parsed.duplicates,
                                            parsed.out_of_range, parsed.missing))
        items[start:end] = [chunk[i] for i in parsed.order]
    outcome.order = tuple(rule_id for rule_id, _ in items)
    return outcome


__all__ = [
    "PermutationParse",
    "RerankOutcome",
    "WindowRecord",
    "parse_permutation",
    "sliding_window_rerank",
    "window_positions",
    "window_prompt",
]
