"""Context assembly for rule selection (contract ``adra-context`` 1.1.0).

Given a task and a corpus of rule units, assemble the rules that apply, with provenance
and within a token budget:

    from adra.context import ContextQuery, ContextSettings, load_corpus, select

    corpus = load_corpus()                      # the bundled synthetic corpus
    query = ContextQuery(task="promote the billing fix to prod", environment="prod",
                         action_classes=("promote",), budget_tokens=4000)
    selection = select(query, corpus, "hybrid", ContextSettings())

Methods (``MethodSpec.name``):

- ``scope_table``: the scope decision table with pinned rules (:mod:`adra.context.scope`);
- ``static_set``: the always-loaded static set (pinned units and instruction files);
- ``bm25``: BM25 top-k (:mod:`adra.context.retrieval`);
- ``hybrid``: hybrid retrieval with reciprocal rank fusion, contextual headers and listwise
  reranking (:mod:`adra.context.retrieval`, :mod:`adra.context.embeddings`,
  :mod:`adra.context.rerank`);
- ``conformal``: scope-gated conformal rule selection with a fail-closed budget preflight
  (:mod:`adra.context.conformal`, :mod:`adra.context.preflight`), over any of the scorers
  above.

The plan-first rule gate with order provenance is :mod:`adra.context.plan_gate`. The
evaluation harness is :mod:`adra.context.evaluate`. BM25 and dense retrieval need the
``context`` extra (``pip install adra[context]``); the scope table, the static set and the
plan gate need nothing beyond the core.
"""

from adra.context.corpus import (
    DEFAULT_CORPUS_DIR,
    Corpus,
    CorpusError,
    load_corpus,
    load_rules,
)
from adra.context.embeddings import ContextExtraMissing
from adra.context.models import (
    ACTION_CLASSES,
    CONTRACT,
    CONTRACT_NAME,
    CONTRACT_VERSION,
    METHOD_NAMES,
    REASON_CLASSES,
    SCOPE_DIMENSIONS,
    SOURCE_KINDS,
    ApplicableRule,
    CompressedUnit,
    ConformalParams,
    ConformalRecord,
    ContextQuery,
    ContextSelection,
    ContextTask,
    CorpusManifest,
    MethodSpec,
    PreflightRecord,
    RuleScope,
    RuleUnit,
    context_schema,
)
from adra.context.selection import fill_budget, rank, select
from adra.context.settings import ContextSettings, load_context_settings

__all__ = [
    "ACTION_CLASSES",
    "CONTRACT",
    "CONTRACT_NAME",
    "CONTRACT_VERSION",
    "DEFAULT_CORPUS_DIR",
    "METHOD_NAMES",
    "REASON_CLASSES",
    "SCOPE_DIMENSIONS",
    "SOURCE_KINDS",
    "ApplicableRule",
    "CompressedUnit",
    "ConformalParams",
    "ConformalRecord",
    "ContextExtraMissing",
    "ContextQuery",
    "ContextSelection",
    "ContextSettings",
    "ContextTask",
    "Corpus",
    "CorpusError",
    "CorpusManifest",
    "MethodSpec",
    "PreflightRecord",
    "RuleScope",
    "RuleUnit",
    "context_schema",
    "fill_budget",
    "load_context_settings",
    "load_corpus",
    "load_rules",
    "rank",
    "select",
]
