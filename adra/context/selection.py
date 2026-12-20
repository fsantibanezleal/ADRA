"""``select(query, corpus, method, settings) -> ContextSelection``.

A selection runs in two steps:

1. :func:`rank`: the scope decision table gives the mandatory set M (when the method has the
   scope layer) and the method ranks the other units:

   - ``scope_table``: the non-pinned rows that hold with a restricted dimension, by
     specificity then id;
   - ``static_set``: the always-loaded static set, the pinned units and the instruction
     files whose location (workspace and repository) holds, in load order (unscoped files
     first, then workspace files, then repository files; then by path and id);
   - ``bm25``: BM25 over title and body;
   - ``hybrid``: BM25 and dense rankings over header plus title plus body, fused by
     reciprocal rank fusion, then reranked listwise; each component switchable, and a
     component that cannot run (no model) is recorded as omitted, never skipped silently.

   With the scope layer, units whose scope fails are removed before ranking.
2. :func:`fill_budget`: M first, whatever the budget; if M alone exceeds the budget the
   selection fails closed (M kept whole, nothing else). Otherwise the ranked candidates are
   taken in rank order (the first ``k`` only, when ``k`` is set); a unit that fits is
   selected whole, a unit that does not fit is listed as dropped and the walk goes on.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from adra.context.corpus import Corpus, as_rules
from adra.context.embeddings import embedder_name
from adra.context.models import (
    ComponentScores,
    ContextQuery,
    ContextSelection,
    DroppedUnit,
    MandatoryUnit,
    MethodRecord,
    MethodSpec,
    RankedCandidate,
    RuleUnit,
    SelectedUnit,
)
from adra.context.retrieval import (
    BM25_VARIANT,
    BM25Ranker,
    HeaderGenerator,
    dense_ranking,
    documents_by_path,
    metadata_header,
    reciprocal_rank_fusion,
    unit_text,
)
from adra.context.scope import ScopeDecision, decide, scope_table_ranking
from adra.context.settings import ContextSettings
from adra.context.tokens import estimator_record, render_unit

OMITTED = "omitted: "


@dataclass
class Ranking:
    """The output of :func:`rank`: M, the ranked candidates and the method record."""

    mandatory: tuple[RuleUnit, ...]
    mandatory_reasons: dict[str, str]
    candidates: tuple[RankedCandidate, ...]
    method: MethodRecord
    rules: dict[str, RuleUnit] = field(default_factory=dict)


def resolve_method(method: str | MethodSpec | None) -> MethodSpec:
    if method is None:
        return MethodSpec()
    if isinstance(method, MethodSpec):
        return method
    return MethodSpec(name=method)


def conformal_base(spec: MethodSpec) -> MethodSpec:
    """The base scorer of a ``conformal`` spec: the same parameters under the base name
    (a spec of another method is returned as it is)."""
    if spec.name != "conformal":
        return spec
    base = spec.conformal.base if spec.conformal is not None else "hybrid"
    return spec.model_copy(update={"name": base, "conformal": None, "k": None})


def _static_order(rule: RuleUnit) -> tuple:
    level = 2 if rule.scope.repositories else (1 if rule.scope.workspaces else 0)
    return (0 if rule.source_kind == "instruction_file" else 1, level, rule.path, rule.id)


def _location_holds(decision: ScopeDecision, rule: RuleUnit) -> bool:
    m = decision.matches[rule.id]
    blocked = set(m.failed) | set(m.unknown)
    return not blocked & {"workspaces", "repositories"}


def _simple_candidates(units: Sequence[RuleUnit], method: str,
                       reason: Any) -> tuple[RankedCandidate, ...]:
    return tuple(RankedCandidate(rule_id=u.id, method=method, rank=i, score=0.0,
                                 reason=reason(u)) for i, u in enumerate(units, start=1))


def _hybrid(query: ContextQuery, pool: Sequence[RuleUnit], spec: MethodSpec,
            settings: ContextSettings, all_rules: Sequence[RuleUnit],
            params: dict[str, Any], components: dict[str, str],
            omitted: list[str]) -> tuple[RankedCandidate, ...]:
    # Contextual headers.
    headers: dict[str, str] = {}
    if spec.headers == "none":
        components["headers"] = "off"
    elif spec.headers == "metadata":
        components["headers"] = "metadata"
        headers = {r.id: metadata_header(r) for r in pool}
    else:
        model, why = settings.header_generator()
        if model is None:
            components["headers"] = f"{OMITTED}{why}; metadata headers used"
            omitted.append("headers_llm")
            headers = {r.id: metadata_header(r) for r in pool}
        else:
            components["headers"] = "llm"
            generator = HeaderGenerator(model, settings.header_cache, settings.header_cache_dir)
            documents = documents_by_path(all_rules)
            headers = {r.id: generator.header(r, documents[r.path]) for r in pool}
            params["header_model"] = generator.model_id
            params["header_prompt"] = "anthropic contextual retrieval (2024-09-19)"
    docs = [(r.id, unit_text(r, headers.get(r.id, ""))) for r in pool]
    rankings: dict[str, list[str]] = {}
    scores: dict[str, dict[str, tuple[float, int]]] = {}
    if spec.bm25:
        components["bm25"] = "on"
        params.update(bm25_k1=spec.bm25_k1, bm25_b=spec.bm25_b, bm25_variant=BM25_VARIANT)
        hits = BM25Ranker(docs, k1=spec.bm25_k1, b=spec.bm25_b).rank(query.task, spec.depth)
        rankings["bm25"] = [h.rule_id for h in hits]
        for h in hits:
            scores.setdefault(h.rule_id, {})["bm25"] = (h.score, h.rank)
    else:
        components["bm25"] = "off"
    if spec.dense:
        components["dense"] = "on"
        embedder = settings.get_embedder()
        params["embedder"] = embedder_name(embedder)
        hits = dense_ranking(query.task, docs, embedder, spec.depth)
        rankings["dense"] = [h.rule_id for h in hits]
        for h in hits:
            scores.setdefault(h.rule_id, {})["dense"] = (h.score, h.rank)
    else:
        components["dense"] = "off"
    params.update(rrf_k=spec.rrf_k, depth=spec.depth)
    fused = reciprocal_rank_fusion(rankings, k=spec.rrf_k, depth=spec.depth)
    order = [f.rule_id for f in fused]
    fused_by_id = {f.rule_id: (f.score, rank) for rank, f in enumerate(fused, start=1)}
    rerank_ranks: dict[str, int] = {}
    if not spec.rerank:
        components["rerank"] = "off"
    else:
        model, why = settings.reranker()
        if model is None:
            components["rerank"] = f"{OMITTED}{why}"
            omitted.append("rerank")
        elif order:
            from adra.context.rerank import sliding_window_rerank

            components["rerank"] = "on"
            head = order[:spec.rerank_depth]
            texts = {r.id: unit_text(r) for r in pool}
            outcome = sliding_window_rerank(
                model, query.task, [(rid, texts[rid]) for rid in head],
                window=spec.rerank_window, step=spec.rerank_step,
                on_invalid=spec.rerank_on_invalid)
            order = list(outcome.order) + order[spec.rerank_depth:]
            rerank_ranks = {rid: i for i, rid in enumerate(outcome.order, start=1)}
            params.update(rerank_model=getattr(model, "model_id", "") or type(model).__name__,
                          rerank_depth=spec.rerank_depth, rerank_window=spec.rerank_window,
                          rerank_step=spec.rerank_step,
                          rerank_on_invalid=spec.rerank_on_invalid,
                          rerank_record=outcome.record())
        else:
            components["rerank"] = "on"
            params["rerank_record"] = {"calls": 0, "repaired": 0, "rejected": 0, "windows": []}
    out = []
    for rank, rule_id in enumerate(order, start=1):
        per = scores.get(rule_id, {})
        fused_score, fused_rank = fused_by_id[rule_id]
        comp = ComponentScores(
            bm25_score=per.get("bm25", (None, None))[0], bm25_rank=per.get("bm25", (None, None))[1],
            dense_score=per.get("dense", (None, None))[0],
            dense_rank=per.get("dense", (None, None))[1],
            fused_score=fused_score, fused_rank=fused_rank,
            rerank_rank=rerank_ranks.get(rule_id))
        parts = [f"{name} rank {per[name][1]}" for name in ("bm25", "dense") if name in per]
        if rule_id in rerank_ranks:
            parts.append(f"reranked to {rerank_ranks[rule_id]}")
        out.append(RankedCandidate(rule_id=rule_id, method="hybrid", rank=rank,
                                   score=fused_score, components=comp,
                                   reason="; ".join(parts) or "fused"))
    return tuple(out)


def rank(query: ContextQuery, corpus: Corpus | Sequence[RuleUnit],
         method: str | MethodSpec | None = None,
         settings: ContextSettings | None = None) -> Ranking:
    """M and the ranked candidates of ``method`` for ``query`` (no budget applied). For the
    ``conformal`` method, the ranking of its base scorer."""
    spec = conformal_base(resolve_method(method))
    settings = settings or ContextSettings()
    rules = as_rules(corpus)
    decision = decide(query, rules)
    mandatory = decision.mandatory if (spec.scope_layer or spec.name == "scope_table") else ()
    taken = {r.id for r in mandatory}
    if spec.scope_layer or spec.name == "scope_table":
        pool = [r for r in rules if r.id not in taken and decision.matches[r.id].status != "fails"]
    else:
        pool = list(rules)
    params: dict[str, Any] = {"scope_layer": spec.scope_layer or spec.name == "scope_table",
                              "k": spec.k}
    components: dict[str, str] = {"scope_layer": "on" if params["scope_layer"] else "off"}
    omitted: list[str] = []
    if spec.name == "scope_table":
        ranked = [r for r in scope_table_ranking(decision) if r.id not in taken]
        candidates = _simple_candidates(ranked, "scope_table", lambda u: decision.reason(u.id))
    elif spec.name == "static_set":
        static = sorted((r for r in pool if (r.pinned or r.source_kind == "instruction_file")
                         and _location_holds(decision, r)), key=_static_order)
        candidates = _simple_candidates(
            static, "static_set",
            lambda u: "static: instruction file loaded at start" if
            u.source_kind == "instruction_file" else "static: pinned rule in a loaded file")
    elif spec.name == "bm25":
        components["bm25"] = "on"
        params.update(bm25_k1=spec.bm25_k1, bm25_b=spec.bm25_b, bm25_variant=BM25_VARIANT,
                      depth=spec.depth)
        docs = [(r.id, unit_text(r)) for r in pool]
        hits = BM25Ranker(docs, k1=spec.bm25_k1, b=spec.bm25_b).rank(query.task, spec.depth)
        candidates = tuple(RankedCandidate(
            rule_id=h.rule_id, method="bm25", rank=h.rank, score=h.score,
            components=ComponentScores(bm25_score=h.score, bm25_rank=h.rank),
            reason=f"bm25 rank {h.rank}") for h in hits)
    else:
        candidates = _hybrid(query, pool, spec, settings, rules, params, components, omitted)
    method_record = MethodRecord(name=spec.name, parameters=params, components=components,
                                 omitted=tuple(omitted))
    return Ranking(mandatory=tuple(mandatory),
                   mandatory_reasons={r.id: "pinned; " + decision.reason(r.id)
                                      for r in mandatory},
                   candidates=candidates, method=method_record,
                   rules={r.id: r for r in rules})


def fill_budget(query: ContextQuery, ranking: Ranking, settings: ContextSettings,
                k: int | None = None, corpus_ref: Any = None) -> ContextSelection:
    """Apply the budget to a ranking (see the module docstring)."""
    estimator = settings.estimator
    budget = query.budget_tokens

    def tokens(rule_id: str) -> int:
        return estimator.count(render_unit(ranking.rules[rule_id]))

    mandatory = tuple(MandatoryUnit(rule_id=r.id, tokens=tokens(r.id),
                                    reason=ranking.mandatory_reasons[r.id])
                      for r in ranking.mandatory)
    m_tokens = sum(m.tokens for m in mandatory)
    selected = [SelectedUnit(rule_id=m.rule_id, tokens=m.tokens, mandatory=True,
                             reason=m.reason) for m in mandatory]
    dropped: list[DroppedUnit] = []
    if m_tokens > budget:
        return ContextSelection(
            query=query, status="fail_closed",
            reason=(f"the mandatory set ({len(mandatory)} pinned rules, {m_tokens} tokens) "
                    f"exceeds the budget of {budget} tokens by {m_tokens - budget}; no pinned "
                    "rule is dropped and no other unit is added"),
            method=ranking.method, mandatory=mandatory, candidates=ranking.candidates,
            selected=tuple(selected), dropped=(), budget_tokens=budget, total_tokens=m_tokens,
            mandatory_tokens=m_tokens, estimator=estimator_record(estimator), corpus=corpus_ref)
    used = m_tokens
    considered = ranking.candidates if k is None else ranking.candidates[:k]
    for candidate in considered:
        cost = tokens(candidate.rule_id)
        if used + cost <= budget:
            used += cost
            selected.append(SelectedUnit(rule_id=candidate.rule_id, tokens=cost,
                                         mandatory=False, rank=candidate.rank,
                                         reason=candidate.reason))
        else:
            dropped.append(DroppedUnit(rule_id=candidate.rule_id, tokens=cost,
                                       rank=candidate.rank))
    chosen = len(selected) - len(mandatory)
    return ContextSelection(
        query=query, status="selected",
        reason=(f"{len(mandatory)} mandatory and {chosen} ranked units in {used} of {budget} "
                f"tokens; {len(dropped)} dropped for budget"),
        method=ranking.method, mandatory=mandatory, candidates=ranking.candidates,
        selected=tuple(selected), dropped=tuple(dropped), budget_tokens=budget,
        total_tokens=used, mandatory_tokens=m_tokens, estimator=estimator_record(estimator),
        corpus=corpus_ref)


def select(query: ContextQuery, corpus: Corpus | Sequence[RuleUnit],
           method: str | MethodSpec | None = None,
           settings: ContextSettings | None = None, *,
           calibration: Any = None) -> ContextSelection:
    """Assemble the rules that apply to ``query`` within its budget, with provenance.

    The ``conformal`` method (contract 1.1.0) cuts its base ranking at the calibrated
    threshold and replaces the budget walk by the budget preflight
    (:func:`adra.context.conformal.select_conformal`); ``calibration`` is a
    :class:`~adra.context.conformal.Calibration` to reuse (default: computed from the
    corpus tasks on the training side of its split).
    """
    spec = resolve_method(method)
    settings = settings or ContextSettings()
    if spec.name == "conformal":
        from adra.context.conformal import select_conformal

        return select_conformal(query, corpus, spec, settings, calibration=calibration)
    ranking = rank(query, corpus, spec, settings)
    ref = corpus.ref() if isinstance(corpus, Corpus) else None
    return fill_budget(query, ranking, settings, k=spec.k, corpus_ref=ref)


__all__ = ["Ranking", "conformal_base", "fill_budget", "rank", "resolve_method", "select"]
