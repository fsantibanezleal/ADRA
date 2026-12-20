"""Spec 4: BM25, dense embeddings, reciprocal rank fusion, contextual headers and the
budget fill, each switchable, composed behind ``select``."""

from __future__ import annotations

import builtins
import json

import pytest
from _context_doubles import HashingTestEmbedder, ScriptedChatModel
from _context_fixtures import query, rule, small_rules
from _helpers import REPO_ROOT


def _settings(**over):
    from adra.context import ContextSettings

    return ContextSettings(embedder=HashingTestEmbedder(), **over)


def _block_import(monkeypatch, name: str) -> None:
    real = builtins.__import__

    def guarded(module, *args, **kwargs):
        if module == name or module.startswith(name + "."):
            raise ImportError(f"No module named {name!r}")
        return real(module, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded)


def test_tokenize_folds_case_and_accents_and_drops_english_and_spanish_stopwords():
    from adra.context.retrieval import tokenize

    assert tokenize("Revisa la EJECUCI\u00d3N del job_prod en Staging, then the deploy!") == [
        "revisa", "ejecucion", "job", "prod", "staging", "deploy"]
    assert tokenize("") == []
    assert tokenize("a\u00f1o pa\u00f1o") == ["ano", "pano"]


def test_bm25_ranks_the_lexical_match_first_and_records_its_parameters():
    from adra.context import MethodSpec, select

    q = query("after the backfill completes what do we check", budget=4000)
    selection = select(q, small_rules(), MethodSpec(name="bm25", scope_layer=False),
                       _settings())
    assert selection.candidates[0].rule_id == "backfill-unpause-after"
    assert selection.candidates[0].components.bm25_rank == 1
    params = selection.method.parameters
    assert params["bm25_k1"] == 1.5 and params["bm25_b"] == 0.75
    assert params["bm25_variant"] == "lucene"
    assert selection.method.components["bm25"] == "on"


def test_bm25_without_the_extra_raises_an_error_naming_it(monkeypatch):
    from adra.context import ContextExtraMissing, select

    _block_import(monkeypatch, "bm25s")
    with pytest.raises(ContextExtraMissing, match=r"adra\[context\]"):
        select(query("backfill"), small_rules(), "bm25", _settings())


def test_the_scope_table_works_without_the_extra(monkeypatch):
    from adra.context import select

    _block_import(monkeypatch, "bm25s")
    _block_import(monkeypatch, "fastembed")
    _block_import(monkeypatch, "numpy")
    selection = select(query("x", environment="prod", action_classes=("deploy",)),
                       small_rules(), "scope_table", _settings())
    assert {s.rule_id for s in selection.selected} == {"secret-never-committed",
                                                       "prod-deploy-via-pipeline"}


def test_dense_without_the_extra_raises_an_error_naming_it(monkeypatch):
    from adra.context import ContextExtraMissing, ContextSettings, MethodSpec, select

    _block_import(monkeypatch, "fastembed")
    spec = MethodSpec(name="hybrid", bm25=False, rerank=False)
    with pytest.raises(ContextExtraMissing, match=r"adra\[context\]"):
        select(query("backfill"), small_rules(), spec, ContextSettings())


def test_reciprocal_rank_fusion_follows_the_equation_with_k_60():
    from adra.context.retrieval import RRF_K, reciprocal_rank_fusion

    assert RRF_K == 60
    fused = reciprocal_rank_fusion({"bm25": ["x", "y", "z"], "dense": ["y", "x", "w"]})
    scores = {item.rule_id: item.score for item in fused}
    assert scores["x"] == pytest.approx(1 / 61 + 1 / 62)
    assert scores["y"] == pytest.approx(1 / 62 + 1 / 61)
    assert scores["z"] == pytest.approx(1 / 63)
    assert scores["w"] == pytest.approx(1 / 63)
    # x and y tie: the tie is broken by the best component rank, then by rule id.
    assert [item.rule_id for item in fused] == ["x", "y", "w", "z"]
    assert fused[0].ranks == {"bm25": 1, "dense": 2}


def test_rrf_ties_are_deterministic_under_input_reordering():
    from adra.context.retrieval import reciprocal_rank_fusion

    a = reciprocal_rank_fusion({"bm25": ["b", "a"], "dense": ["a", "b"]})
    b = reciprocal_rank_fusion({"dense": ["a", "b"], "bm25": ["b", "a"]})
    assert [i.rule_id for i in a] == [i.rule_id for i in b] == ["a", "b"]


def test_hybrid_fuses_bm25_and_dense_and_records_every_component():
    from adra.context import MethodSpec, select

    spec = MethodSpec(name="hybrid", scope_layer=False)
    selection = select(query("backfill completes unpause live job"), small_rules(), spec,
                       _settings())
    top = selection.candidates[0]
    assert top.rule_id == "backfill-unpause-after"
    assert top.components.bm25_rank is not None
    assert top.components.dense_rank is not None
    assert top.components.fused_rank == 1
    comps = selection.method.components
    assert comps["bm25"] == "on" and comps["dense"] == "on"
    assert comps["headers"] == "metadata"
    assert comps["rerank"].startswith("omitted")
    assert "rerank" in selection.method.omitted
    assert selection.method.parameters["rrf_k"] == 60
    assert selection.method.parameters["embedder"] == "test-double:hashing-64"


def test_hybrid_components_are_switchable():
    from adra.context import MethodSpec, select

    spec = MethodSpec(name="hybrid", scope_layer=False, dense=False, headers="none",
                      rerank=False)
    selection = select(query("backfill completes"), small_rules(), spec, _settings())
    assert all(c.components.dense_rank is None for c in selection.candidates)
    comps = selection.method.components
    assert comps["dense"] == "off" and comps["headers"] == "off" and comps["rerank"] == "off"
    assert selection.method.omitted == ()
    with pytest.raises(ValueError, match="at least one"):
        MethodSpec(name="hybrid", bm25=False, dense=False)


def test_the_metadata_header_names_kind_scope_and_heading_trail():
    from adra.context.retrieval import metadata_header

    unit = rule("ingest-tests-layout", "body", repositories=("ingest-*",),
                task_types=("code_review",))
    header = metadata_header(unit)
    assert "memory_fact" in header
    assert "Rules > ingest-tests-layout" in header
    assert "ingest-*" in header and "code_review" in header
    assert header.endswith("\n")


def test_llm_headers_go_through_the_seam_and_are_cached_by_content_hash(monkeypatch):
    from adra.context import MethodSpec, retrieval, select
    from adra.nodes import Node

    model = ScriptedChatModel(["Situates the rule in the deployment runbook."])
    seen: list = []
    real = retrieval.invoke_text

    def spy(m, system, user, node):
        seen.append(node)
        return real(m, system, user, node)

    monkeypatch.setattr(retrieval, "invoke_text", spy)
    settings = _settings(header_model=model)
    spec = MethodSpec(name="hybrid", scope_layer=False, headers="llm", rerank=False)
    rules = small_rules()
    first = select(query("backfill"), rules, spec, settings)
    calls_after_first = len(model.calls)
    second = select(query("backfill"), rules, spec, settings)
    assert calls_after_first == len(rules)
    assert len(model.calls) == calls_after_first  # second select reads the cache
    assert set(seen) == {Node.DOCUMENT}
    assert first.method.components["headers"] == "llm"
    assert second.method.parameters["header_model"] == "scripted:test"
    assert "<chunk>" in model.calls[0][1] and "<document>" in model.calls[0][1]


def test_llm_headers_without_a_model_fall_back_to_metadata_and_record_it():
    from adra.context import MethodSpec, select

    spec = MethodSpec(name="hybrid", scope_layer=False, headers="llm", rerank=False)
    selection = select(query("backfill"), small_rules(), spec, _settings())
    assert selection.method.components["headers"].startswith("omitted")
    assert "metadata" in selection.method.components["headers"]
    assert "headers_llm" in selection.method.omitted


def test_the_budget_fill_never_cuts_a_unit_and_lists_what_it_dropped():
    from adra.context import MethodSpec, select
    from adra.context.tokens import CharsPerTokenEstimator, render_unit

    rules = small_rules() + [rule("long-one", "backfill " * 400, kind="topic_page")]
    estimator = CharsPerTokenEstimator()
    by_id = {r.id: r for r in rules}
    q = query("backfill unpause", budget=120)
    selection = select(q, rules, MethodSpec(name="bm25", scope_layer=False), _settings())
    assert selection.total_tokens <= 120
    for unit in selection.selected:
        assert unit.tokens == estimator.count(render_unit(by_id[unit.rule_id]))
    dropped = {d.rule_id for d in selection.dropped}
    assert "long-one" in dropped
    assert all(d.tokens > 0 and d.reason == "budget" for d in selection.dropped)
    assert not dropped & {s.rule_id for s in selection.selected}


def test_top_k_cuts_the_ranked_candidates():
    from adra.context import MethodSpec, select

    spec = MethodSpec(name="bm25", scope_layer=False, k=1)
    selection = select(query("backfill unpause timestamps utc", budget=4000), small_rules(),
                       spec, _settings())
    assert len(selection.selected) == 1


def test_two_selects_with_the_same_inputs_are_identical():
    from adra.context import select

    q = query("ship the prod release and check the backfill", environment="prod",
              action_classes=("deploy",))
    a = select(q, small_rules(), "hybrid", _settings())
    b = select(q, small_rules(), "hybrid", _settings())
    assert a.model_dump_json() == b.model_dump_json()


def test_the_selection_records_the_estimator_and_validates_against_the_schema():
    import jsonschema

    from adra.context import select

    selection = select(query("backfill"), small_rules(), "hybrid", _settings())
    assert selection.estimator.name == "chars_per_token_4"
    assert selection.estimator.live is False
    schema = json.loads((REPO_ROOT / "docs" / "contracts" / "adra-context.schema.json")
                        .read_text(encoding="utf-8"))
    sub = {"$schema": schema["$schema"], "$defs": schema["$defs"],
           "$ref": "#/$defs/ContextSelection"}
    errors = list(jsonschema.Draft202012Validator(sub).iter_errors(
        selection.model_dump(mode="json")))
    assert not errors, errors[0].message


def test_select_accepts_a_loaded_corpus():
    from adra.context import load_corpus, select

    corpus = load_corpus()
    task = corpus.tasks[0]
    selection = select(task.query, corpus, "bm25", _settings())
    assert selection.corpus is not None
    assert selection.corpus.sha256 == corpus.manifest.sha256
