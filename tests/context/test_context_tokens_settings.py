"""The token estimator protocol (offline default and the optional live count) and the
context settings (environment read once, at build time)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import SecretStr


class _FakeCount:
    def __init__(self, tokens: int) -> None:
        self.input_tokens = tokens


class _FakeMessages:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def count_tokens(self, **kwargs):
        self.calls.append(kwargs)
        return _FakeCount(len(kwargs["messages"][0]["content"]) // 3 + 4)


class _FakeClient:
    def __init__(self) -> None:
        self.messages = _FakeMessages()


def test_the_offline_estimator_is_declared_and_deterministic():
    from adra.context.tokens import CharsPerTokenEstimator

    estimator = CharsPerTokenEstimator()
    assert estimator.name == "chars_per_token_4"
    assert estimator.live is False
    assert estimator.count("") == 0
    assert estimator.count("abcd") == 1
    assert estimator.count("abcde") == 2
    assert estimator.count("\u00f1" * 8) == 2
    assert "4 characters" in estimator.method


def test_render_unit_is_what_the_budget_counts():
    from _context_fixtures import rule

    from adra.context.tokens import render_unit

    unit = rule("r", "The body.", title="Title")
    assert render_unit(unit) == "Title\n\nThe body."


def test_the_live_estimator_uses_the_count_endpoint_and_caches_by_content():
    from adra.context.tokens import AnthropicTokenEstimator

    client = _FakeClient()
    estimator = AnthropicTokenEstimator(api_key=SecretStr("k"), model="claude-haiku-5-5",
                                        client=client)
    assert estimator.live is True
    assert estimator.name == "anthropic_count_tokens:claude-haiku-5-5"
    first = estimator.count("some rule text")
    second = estimator.count("some rule text")
    assert first == second
    assert len(client.messages.calls) == 1
    call = client.messages.calls[0]
    assert call["model"] == "claude-haiku-5-5"
    assert call["messages"] == [{"role": "user", "content": "some rule text"}]
    assert estimator.count("") == 0


def test_the_live_estimator_needs_a_key():
    from adra.config import Settings
    from adra.context.tokens import live_estimator

    with pytest.raises(ValueError, match="key"):
        live_estimator(Settings())


def test_context_settings_never_read_the_environment(monkeypatch):
    from adra.context import ContextSettings

    monkeypatch.setenv("ADRA_CONTEXT_MODEL_CACHE", "somewhere")
    monkeypatch.setenv("ADRA_CONTEXT_EMBEDDING_MODEL", "other/model")
    settings = ContextSettings()
    assert settings.model_cache_dir is None
    assert settings.embedding_model == "sentence-transformers/paraphrase-multilingual-mpnet-base-v2"


def test_load_context_settings_reads_a_snapshot_once(tmp_path):
    from adra.context import load_context_settings

    env = {"ADRA_CONTEXT_MODEL_CACHE": str(tmp_path / "models"),
           "ADRA_CONTEXT_EMBEDDING_MODEL": "intfloat/multilingual-e5-large",
           "ADRA_CONTEXT_HEADER_CACHE": str(tmp_path / "headers")}
    settings = load_context_settings(environ=env, dotenv=None)
    assert settings.model_cache_dir == Path(tmp_path / "models")
    assert settings.embedding_model == "intfloat/multilingual-e5-large"
    assert settings.header_cache_dir == Path(tmp_path / "headers")
    assert settings.adra.provider == "mock"
    assert settings.estimator.name == "chars_per_token_4"
    env["ADRA_CONTEXT_MODEL_CACHE"] = "changed later"
    assert settings.model_cache_dir == Path(tmp_path / "models")


def test_load_context_settings_selects_the_live_estimator_only_with_a_key():
    from adra.context import load_context_settings

    without = load_context_settings(environ={"ADRA_CONTEXT_TOKEN_ESTIMATOR": "anthropic"},
                                    dotenv=None)
    assert without.estimator.name == "chars_per_token_4"
    assert any("no Anthropic key" in n for n in without.notes)
    with_key = load_context_settings(environ={"ADRA_CONTEXT_TOKEN_ESTIMATOR": "anthropic",
                                              "ANTHROPIC_API_KEY": "sk-test"}, dotenv=None)
    assert with_key.estimator.live is True
    assert with_key.estimator.name.startswith("anthropic_count_tokens:")


def test_the_reranker_model_comes_from_the_catalog_role():
    from adra.config import Settings
    from adra.context import ContextSettings

    offline = ContextSettings()
    model, reason = offline.reranker()
    assert model is None and "no model" in reason
    keyed = ContextSettings(adra=Settings(provider="anthropic",
                                          api_keys={"anthropic": "sk-test"}))
    pytest.importorskip("pydantic_ai")
    model, reason = keyed.reranker()
    assert model is not None
    assert model.model_id == "anthropic:" + keyed.adra.role("judge")[1]


def test_the_embedder_is_built_from_the_settings_and_names_the_cache(tmp_path):
    pytest.importorskip("fastembed")
    from adra.context import ContextSettings
    from adra.context.embeddings import FastEmbedEmbedder

    settings = ContextSettings(model_cache_dir=tmp_path / "cache")
    embedder = settings.get_embedder()
    assert isinstance(embedder, FastEmbedEmbedder)
    assert embedder.cache_dir == tmp_path / "cache"
    assert embedder.name == ("fastembed:sentence-transformers/"
                             "paraphrase-multilingual-mpnet-base-v2")
    assert settings.get_embedder() is embedder
