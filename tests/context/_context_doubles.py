"""Test doubles for the context-assembly tests. Never shipped as a method.

``HashingTestEmbedder`` is a deterministic bag-of-words embedder: every token of the shared
tokenizer is hashed (SHA-256) into one of ``dimension`` buckets and the vector is L2
normalized. It lets the dense and hybrid paths run in tests without downloading a model.
It lives under ``tests/`` on purpose: no module of the ``adra`` package imports it, and the
hygiene test checks that.

``ScriptedChatModel`` is a ``ChatModel`` that answers with recorded responses in order and
keeps every call, so a test can assert what went through the model seam.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path

from adra.llm import ChatModel

DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "context"


def recorded_responses() -> dict[str, str]:
    """The recorded reranker responses (``tests/data/context/rerank_responses.json``)."""
    return json.loads((DATA_DIR / "rerank_responses.json").read_text(encoding="utf-8"))


class HashingTestEmbedder:
    """Deterministic hashing embedder (a test double, never a method)."""

    def __init__(self, dimension: int = 64) -> None:
        self.dimension = dimension
        self.name = f"test-double:hashing-{dimension}"
        self.calls = 0

    def _vector(self, text: str) -> list[float]:
        from adra.context.retrieval import tokenize

        vec = [0.0] * self.dimension
        for token in tokenize(text):
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            vec[int.from_bytes(digest[:4], "big") % self.dimension] += 1.0
        norm = sum(v * v for v in vec) ** 0.5
        return [v / norm for v in vec] if norm else vec

    def embed_documents(self, texts: Sequence[str]):
        import numpy as np

        self.calls += 1
        return np.array([self._vector(t) for t in texts], dtype="float64").reshape(
            len(texts), self.dimension)

    def embed_queries(self, texts: Sequence[str]):
        return self.embed_documents(texts)

    def describe(self) -> dict:
        return {"name": self.name, "dimension": self.dimension}


class ScriptedChatModel(ChatModel):
    """Answers with the given responses in order (the last one repeats); records calls."""

    def __init__(self, responses: Sequence[str], model_id: str = "scripted:test") -> None:
        self.responses = list(responses)
        self.model_id = model_id
        self.calls: list[tuple[str, str]] = []

    def generate(self, system: str, user: str) -> str:
        self.calls.append((system, user))
        index = min(len(self.calls) - 1, len(self.responses) - 1)
        return self.responses[index]
