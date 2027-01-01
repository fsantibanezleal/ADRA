"""I-07: the model catalog (data file, settings overrides, optional live listing)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import httpx
import pytest
from _helpers import REPO_ROOT, make_settings

from adra import catalog
from adra.catalog import ModelInfo, default_model, list_models, load_data
from adra.config import Settings
from adra.config import default_model as provider_default

FIXTURE = Path(__file__).parent / "data" / "models_api_page.json"
PRIMARY_HOSTS = ("https://platform.claude.com/",)
FACT_FIELDS = ("context_window", "max_output", "price_in_per_mtok", "price_out_per_mtok", "line")


def _mock_client(status: int = 200, body: dict | None = None) -> httpx.Client:
    payload = body if body is not None else json.loads(FIXTURE.read_text(encoding="utf-8"))

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/v1/models")
        return httpx.Response(status, json=payload if status == 200 else {"error": "boom"})

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_every_verified_fact_cites_a_primary_page_with_the_date_read():
    data = load_data()
    verified = [m for m in data.models if m.source == "verified-doc"]
    assert {m.id for m in verified} >= {"claude-opus-5-6", "claude-sonnet-5-6", "claude-opus-5-5",
                                         "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2"}
    for model in verified:
        covered: set[str] = set()
        for ref in model.sources:
            doc = data.sources[ref.ref]
            assert doc.url.startswith(PRIMARY_HOSTS), doc.url
            assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", doc.read_on)
            covered |= set(ref.fields)
        for name in FACT_FIELDS + ("id",):
            if getattr(model, name) is not None:
                assert name in covered, f"{model.id}.{name} has no source"


def test_verified_values_match_the_pages_read():
    by_id = {m.id: m for m in load_data().models}
    opus = by_id["claude-opus-5-5"]
    assert (opus.context_window, opus.max_output) == (1_000_000, 128_000)
    assert (opus.price_in_per_mtok, opus.price_out_per_mtok) == (4.0, 20.0)
    haiku = by_id["claude-haiku-5-5"]
    assert (haiku.price_in_per_mtok, haiku.price_out_per_mtok) == (0.10, 0.50)
    # Read on 2027-01-01: the two 5.6 models, each with a 1M context window and 128K max output.
    opus56, sonnet56 = by_id["claude-opus-5-6"], by_id["claude-sonnet-5-6"]
    assert (opus56.context_window, opus56.max_output) == (1_000_000, 128_000)
    assert (opus56.price_in_per_mtok, opus56.price_out_per_mtok) == (4.0, 20.0)
    assert (sonnet56.context_window, sonnet56.max_output) == (1_000_000, 128_000)
    assert (sonnet56.price_in_per_mtok, sonnet56.price_out_per_mtok) == (2.0, 10.0)
    assert opus56.checked_at == sonnet56.checked_at == "2027-01-01"
    # The models page says to read the line from the Models API, never to infer it.
    assert all(m.line is None for m in by_id.values() if m.source != "api")


def test_config_entries_state_no_unsupported_fact():
    for model in load_data().models:
        if model.source == "config":
            assert all(getattr(model, name) is None for name in FACT_FIELDS), model.id


def test_data_file_holds_no_credential():
    text = (REPO_ROOT / "adra" / "data" / "models.json").read_text(encoding="utf-8")
    assert not re.search(r"sk-[A-Za-z0-9_-]{8,}", text)
    keys = re.findall(r'"([A-Za-z_]+)"\s*:', text)
    assert not [k for k in keys if re.search(r"(api_?key|secret|token|password)", k, re.IGNORECASE)]


def test_availability_comes_from_configured_state(tmp_path):
    offline = {m.id: m for m in list_models(make_settings(tmp_path)).models}
    assert offline["claude-opus-5-5"].available is False
    assert "no API key" in offline["claude-opus-5-5"].availability_reason
    keyed = make_settings(tmp_path, provider="anthropic", api_keys={"anthropic": "test-key"})
    online = {m.id: m for m in list_models(keyed).models}
    assert online["claude-opus-5-5"].available is True
    assert {m.id: m for m in list_models(keyed, provider="ollama").models}["llama3.1"].available


def test_offline_listing_never_calls_out(tmp_path, monkeypatch):
    def refuse(*_a, **_k):
        raise AssertionError("no network call expected")

    monkeypatch.setattr(httpx.Client, "send", refuse)
    keyed = make_settings(tmp_path, provider="anthropic", api_keys={"anthropic": "test-key"})
    result = list_models(keyed)
    assert result.models and all(r.status == "skipped" for r in result.reports)


def test_live_listing_merges_api_values_and_lists_unknown_models(tmp_path):
    keyed = make_settings(tmp_path, provider="anthropic", api_keys={"anthropic": "test-key"})
    result = list_models(keyed, provider="anthropic", live=True, http_client=_mock_client())
    report = {r.provider: r for r in result.reports}["anthropic"]
    assert report.status == "ok" and report.count == 2
    by_id = {m.id: m for m in result.models}
    opus = by_id["claude-opus-5-5"]
    assert opus.line == "opus" and opus.price_in_per_mtok == 4.0
    assert any("line" in ref.fields and ref.url.endswith("/v1/models") for ref in opus.sources)
    preview = by_id["example-preview-model"]
    assert preview.source == "api"
    assert preview.price_in_per_mtok is None and preview.price_out_per_mtok is None
    assert preview.context_window == 200_000


def test_failed_live_listing_keeps_the_data_and_reports_the_failure(tmp_path):
    keyed = make_settings(tmp_path, provider="anthropic", api_keys={"anthropic": "test-key"})
    result = list_models(keyed, provider="anthropic", live=True,
                         http_client=_mock_client(status=500))
    report = {r.provider: r for r in result.reports}["anthropic"]
    assert report.status == "failed" and report.reason
    assert {m.id for m in result.models} >= {"claude-opus-5-5", "claude-haiku-5-5"}


def test_live_listing_without_a_key_is_skipped(tmp_path):
    result = list_models(make_settings(tmp_path), provider="anthropic", live=True,
                         http_client=_mock_client())
    report = {r.provider: r for r in result.reports}["anthropic"]
    assert report.status == "skipped" and "no API key" in report.reason


def test_other_providers_serve_data_and_config_only(tmp_path):
    keyed = make_settings(tmp_path, provider="openai", api_keys={"openai": "test-key"})
    result = list_models(keyed, provider="openai", live=True, http_client=_mock_client())
    assert {r.provider: r for r in result.reports}["openai"].status == "unsupported"
    assert [m.source for m in result.models] == ["config"]


def test_models_named_by_settings_are_listed_as_config(tmp_path):
    settings = make_settings(tmp_path, provider="anthropic", model="example-proxy-model",
                             role_models={"critic": "anthropic:claude-opus-5-5"})
    by_id = {m.id: m for m in list_models(settings, provider="anthropic").models}
    assert by_id["example-proxy-model"].source == "config"
    assert by_id["example-proxy-model"].context_window is None


def test_role_defaults_come_from_data_and_settings():
    data = load_data()
    assert Settings(provider="anthropic").role("critic")[1] == data.defaults["anthropic"]["critic"]
    assert default_model(Settings(provider="anthropic"), "plan") == data.defaults["anthropic"]["plan"]
    routed = Settings(provider="anthropic", role_models={"judge": "anthropic:claude-opus-5-5"})
    assert default_model(routed, "judge") == "claude-opus-5-5"
    assert provider_default("groq") == data.defaults["groq"]["generate"]
    assert Settings().model == data.defaults["mock"]["generate"]
    with pytest.raises(ValueError, match="role"):
        default_model(Settings(), "nonexistent-role")


def test_config_holds_no_model_literal():
    source = (REPO_ROOT / "adra" / "config.py").read_text(encoding="utf-8")
    assert "claude-" not in source and "gpt-4o" not in source
    assert not re.search(r"llama-?\d", source, re.IGNORECASE)


def test_model_info_matches_the_published_field_set():
    assert set(ModelInfo.model_fields) >= {
        "id", "alias", "display_name", "provider", "line", "context_window", "max_output",
        "price_in_per_mtok", "price_out_per_mtok", "source", "checked_at", "available"}
    assert catalog.CATALOG_SOURCES == ("verified-doc", "api", "config")
