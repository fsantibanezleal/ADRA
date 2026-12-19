"""Local dense embeddings (ADR-0011).

:class:`Embedder` is the protocol the dense component uses: ``embed_documents`` and
``embed_queries`` return one L2-normalized vector per text as a ``numpy`` array of shape
``(n, dimension)``, and ``name`` is recorded on every selection.

The one shipped backend is :class:`FastEmbedEmbedder`: the ``fastembed`` library (ONNX
Runtime, CPU) with the multilingual model
``sentence-transformers/paraphrase-multilingual-mpnet-base-v2`` by default (Apache-2.0, 768
dimensions, mean pooling, about 1 GB of ONNX weights; fastembed cuts a text at 512 word
pieces, so a whole rule unit is embedded). The model weights download once
into the configured cache directory (``ContextSettings.model_cache_dir``, read from
``ADRA_CONTEXT_MODEL_CACHE`` when the settings are built); the model loads on the first
call, not when the embedder is built. Without the ``context`` extra, building or calling it
raises :class:`ContextExtraMissing`, which names the extra.

Vectors are cached in memory by the SHA-256 of the text, so a text is embedded once per
embedder.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

DEFAULT_EMBEDDING_MODEL = "sentence-transformers/paraphrase-multilingual-mpnet-base-v2"
EXTRA_HINT = "pip install adra[context]"


class ContextExtraMissing(ImportError):
    """A component of context assembly needs the ``context`` extra, which is not installed."""

    def __init__(self, component: str, module: str) -> None:
        super().__init__(f"{component} needs the `context` extra ({EXTRA_HINT}); "
                         f"missing module: {module}")
        self.component = component
        self.module_name = module


def require_numpy(component: str) -> Any:
    try:
        import numpy
    except ImportError as exc:
        raise ContextExtraMissing(component, "numpy") from exc
    return numpy


@runtime_checkable
class Embedder(Protocol):
    name: str

    def embed_documents(self, texts: Sequence[str]) -> Any: ...

    def embed_queries(self, texts: Sequence[str]) -> Any: ...


class FastEmbedEmbedder:
    """Dense embeddings through ``fastembed`` (ONNX Runtime on the CPU)."""

    def __init__(self, model_name: str = DEFAULT_EMBEDDING_MODEL,
                 cache_dir: Path | str | None = None, *, threads: int | None = None) -> None:
        try:
            import fastembed  # noqa: F401 - availability check only; the model loads lazily
        except ImportError as exc:
            raise ContextExtraMissing("dense retrieval", "fastembed") from exc
        self.model_name = model_name
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None
        self.threads = threads
        self.name = f"fastembed:{model_name}"
        self.dimension: int | None = None
        self._model: Any = None
        self._cache: dict[str, Any] = {}

    def _load(self) -> Any:
        if self._model is None:
            from fastembed import TextEmbedding

            kwargs: dict[str, Any] = {"model_name": self.model_name}
            if self.cache_dir is not None:
                kwargs["cache_dir"] = str(self.cache_dir)
            if self.threads is not None:
                kwargs["threads"] = self.threads
            self._model = TextEmbedding(**kwargs)
        return self._model

    def _embed(self, texts: Sequence[str]) -> Any:
        np = require_numpy("dense retrieval")
        keys = [hashlib.sha256(t.encode("utf-8")).hexdigest() for t in texts]
        todo = [(k, t) for k, t in dict(zip(keys, texts, strict=True)).items()
                if k not in self._cache]
        if todo:
            vectors = list(self._load().embed([t for _, t in todo], batch_size=32))
            for (key, _), vector in zip(todo, vectors, strict=True):
                v = np.asarray(vector, dtype="float64")
                norm = float(np.linalg.norm(v))
                self._cache[key] = v / norm if norm else v
                self.dimension = int(v.shape[0])
        if not keys:
            return np.zeros((0, self.dimension or 0))
        return np.vstack([self._cache[k] for k in keys])

    def embed_documents(self, texts: Sequence[str]) -> Any:
        return self._embed(texts)

    def embed_queries(self, texts: Sequence[str]) -> Any:
        return self._embed(texts)


# Backends a ContextSettings can build by name. Tests inject their own embedder object;
# nothing here can construct one.
EMBEDDER_BACKENDS = {"fastembed": FastEmbedEmbedder}


def embedder_name(embedder: Any) -> str:
    return str(getattr(embedder, "name", type(embedder).__name__))


__all__ = [
    "DEFAULT_EMBEDDING_MODEL",
    "EMBEDDER_BACKENDS",
    "ContextExtraMissing",
    "Embedder",
    "FastEmbedEmbedder",
    "embedder_name",
    "require_numpy",
]
