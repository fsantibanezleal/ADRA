"""Spec 4: listwise reranking after RankGPT (Sun et al., EMNLP 2023) with sliding windows,
through the chat model seam; an output that is not a valid permutation is repaired by the
published rule or rejected, and always recorded."""

from __future__ import annotations

import pytest
from _context_doubles import HashingTestEmbedder, ScriptedChatModel, recorded_responses
from _context_fixtures import query, small_rules


def _passages(n: int) -> list[tuple[str, str]]:
    return [(f"r{i}", f"passage number {i}") for i in range(1, n + 1)]


def test_a_valid_permutation_is_accepted():
    from adra.context.rerank import parse_permutation

    parsed = parse_permutation(recorded_responses()["valid_three"], 3)
    assert parsed.order == (1, 2, 0)
    assert parsed.status == "valid"
    assert parsed.duplicates == 0 and parsed.out_of_range == 0 and parsed.missing == 0


def test_the_published_repair_rule_handles_duplicates_out_of_range_and_missing_ids():
    from adra.context.rerank import parse_permutation

    responses = recorded_responses()
    dup = parse_permutation(responses["duplicates"], 3)
    assert dup.order == (1, 0, 2) and dup.status == "repaired" and dup.duplicates == 1
    oor = parse_permutation(responses["out_of_range"], 3)
    assert oor.order == (0, 2, 1) and oor.status == "repaired" and oor.out_of_range == 2
    assert oor.missing == 1
    missing = parse_permutation(responses["missing"], 3)
    assert missing.order == (2, 0, 1) and missing.missing == 2
    prose = parse_permutation(responses["prose_with_ids"], 3)
    assert prose.order == (2, 0, 1) and prose.status == "repaired"


def test_an_output_with_no_identifier_is_rejected_and_keeps_the_input_order():
    from adra.context.rerank import parse_permutation

    parsed = parse_permutation(recorded_responses()["no_identifier"], 3)
    assert parsed.status == "rejected"
    assert parsed.order == (0, 1, 2)


def test_the_reject_policy_never_uses_a_repaired_order():
    from adra.context.rerank import parse_permutation

    parsed = parse_permutation(recorded_responses()["duplicates"], 3, on_invalid="reject")
    assert parsed.status == "rejected" and parsed.order == (0, 1, 2)


@pytest.mark.parametrize(("depth", "expected"), [
    (40, [(20, 40), (10, 30), (0, 20)]),
    (45, [(25, 45), (15, 35), (5, 25), (0, 20)]),
    (12, [(0, 12)]),
    (20, [(0, 20)]),
])
def test_sliding_windows_run_from_the_bottom_to_the_top(depth, expected):
    from adra.context.rerank import window_positions

    assert window_positions(depth, window=20, step=10) == expected


def test_the_reranker_calls_the_model_through_the_seam(monkeypatch):
    from adra.context import rerank
    from adra.context.rerank import sliding_window_rerank
    from adra.nodes import Node

    seen: list = []
    real = rerank.invoke_text

    def spy(model, system, user, node):
        seen.append(node)
        return real(model, system, user, node)

    monkeypatch.setattr(rerank, "invoke_text", spy)
    model = ScriptedChatModel([recorded_responses()["reverse_three"]])
    outcome = sliding_window_rerank(model, "which rule", _passages(3), window=20, step=10)
    assert outcome.order == ("r3", "r2", "r1")
    assert seen == [Node.JUDGE]
    assert outcome.calls == 1 and outcome.repaired == 0 and outcome.rejected == 0
    system, user = model.calls[0]
    assert "RankGPT" in system
    assert "I will provide you with 3 passages, each indicated by number identifier []." in user
    assert "Rank the 3 passages above based on their relevance to the search query." in user
    assert "[1] passage number 1" in user


def test_windows_compose_like_the_reference_implementation():
    from adra.context.rerank import sliding_window_rerank

    # Depth 30, window 20, step 10: windows (10, 30) then (0, 20). The model reverses each
    # window, so the bottom window's best item moves up and is reranked again at the top.
    model = ScriptedChatModel([" > ".join(f"[{i}]" for i in range(20, 0, -1))])
    passages = _passages(30)
    outcome = sliding_window_rerank(model, "q", passages, window=20, step=10)
    assert outcome.calls == 2
    after_first = [p[0] for p in passages[:10]] + [p[0] for p in passages[10:30]][::-1]
    expected = after_first[:20][::-1] + after_first[20:]
    assert list(outcome.order) == expected
    assert [w.start for w in outcome.windows] == [10, 0]


def test_a_rejected_window_is_recorded_and_the_fused_order_kept():
    from adra.context import ContextSettings, MethodSpec, select
    from adra.llm import MockChatModel

    settings = ContextSettings(embedder=HashingTestEmbedder(), rerank_model=MockChatModel())
    spec = MethodSpec(name="hybrid", scope_layer=False)
    selection = select(query("backfill completes"), small_rules(), spec, settings)
    unranked = select(query("backfill completes"), small_rules(),
                      MethodSpec(name="hybrid", scope_layer=False, rerank=False),
                      ContextSettings(embedder=HashingTestEmbedder()))
    assert selection.method.components["rerank"] == "on"
    record = selection.method.parameters["rerank_record"]
    assert record["rejected"] == record["calls"] >= 1
    assert [c.rule_id for c in selection.candidates] == [c.rule_id for c in
                                                         unranked.candidates]
    assert all(c.components.rerank_rank is not None for c in selection.candidates[:6])


def test_a_repaired_window_is_recorded_on_the_selection():
    from adra.context import ContextSettings, MethodSpec, select

    model = ScriptedChatModel([recorded_responses()["duplicates"]])
    settings = ContextSettings(embedder=HashingTestEmbedder(), rerank_model=model)
    spec = MethodSpec(name="hybrid", scope_layer=False, rerank_depth=3)
    selection = select(query("backfill completes"), small_rules(), spec, settings)
    record = selection.method.parameters["rerank_record"]
    assert record["repaired"] == 1 and record["rejected"] == 0
    assert record["windows"][0]["status"] == "repaired"
    assert record["windows"][0]["duplicates"] == 1
    assert selection.method.parameters["rerank_model"] == "scripted:test"
