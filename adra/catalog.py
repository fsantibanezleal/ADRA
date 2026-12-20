"""The model catalog (improvement I-07).

One place answers "which models can this engine use, what do they cost, how much context
do they take": the data file ``adra/data/models.json``, the models the run settings name,
and, when asked and when a key is configured, the provider's own listing.

- Every value in the data file traces to a primary page (its URL and the date it was
  read); a value no primary page states is ``null``. Config entries (the engine's
  configured default of a provider) carry no fact at all.
- ``available`` comes from the configured state: a keyless provider, or a key for the
  provider in the settings. The catalog never stores or prints a credential.
- A live listing (``live=True``) reads the Anthropic Models API through the ``anthropic``
  SDK (the ``llm`` extra). Other providers serve data and config only. A failed listing
  keeps the data values and reports the failure; it never empties the list. A live model
  absent from the data file is listed with ``source: "api"`` and null prices (prices only
  ever come from a pricing page).

:func:`default_model` resolves the model of a flow role (plan, generate, critic, judge,
refute) from the settings and the data file's per-provider defaults, which replace the
literals ``adra/config.py`` used to hold.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, model_validator

if TYPE_CHECKING:
    import httpx

    from adra.config import Settings

__all__ = [
    "CATALOG_SOURCES",
    "CatalogData",
    "CatalogEntry",
    "ListingReport",
    "ModelCatalog",
    "ModelInfo",
    "SourceRef",
    "data_default",
    "default_model",
    "list_models",
    "load_data",
]

CATALOG_SOURCES: tuple[str, ...] = ("verified-doc", "api", "config")
CatalogSource = Literal["verified-doc", "api", "config"]
ROLES: tuple[str, ...] = ("plan", "generate", "critic", "judge", "refute")
DATA_FILE = Path(__file__).resolve().parent / "data" / "models.json"
MODELS_API_URL = "https://api.anthropic.com/v1/models"
_ANTHROPIC_BASE = "https://api.anthropic.com"
_KEYLESS = ("mock", "ollama")


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SourceDoc(_Frozen):
    """A primary page values were read from, and when."""

    title: str
    url: str
    read_on: str


class FieldSource(_Frozen):
    """Which fields of an entry one source supports."""

    ref: str
    fields: tuple[str, ...]
    note: str = ""


class ProviderSpec(_Frozen):
    live_listing: bool = False


class CatalogEntry(_Frozen):
    """One model as the data file states it (facts only from the cited sources)."""

    id: str
    alias: str | None = None
    display_name: str
    provider: str
    line: str | None = None
    context_window: int | None = None
    max_output: int | None = None
    price_in_per_mtok: float | None = None
    price_out_per_mtok: float | None = None
    source: CatalogSource
    checked_at: str | None = None
    sources: tuple[FieldSource, ...] = ()
    notes: str = ""


class CatalogData(_Frozen):
    """The validated data file."""

    schema_version: str
    description: str = ""
    sources: dict[str, SourceDoc]
    providers: dict[str, ProviderSpec]
    models: tuple[CatalogEntry, ...]
    defaults: dict[str, dict[str, str]]
    fallback_provider: str = "mock"

    @model_validator(mode="after")
    def _consistent(self) -> CatalogData:
        for entry in self.models:
            for ref in entry.sources:
                if ref.ref not in self.sources:
                    raise ValueError(f"model {entry.id!r} cites unknown source {ref.ref!r}")
            if entry.source == "config" and any(getattr(entry, name) is not None for name in (
                    "line", "context_window", "max_output", "price_in_per_mtok",
                    "price_out_per_mtok")):
                raise ValueError(f"config entry {entry.id!r} states a fact without a source")
        for provider, table in self.defaults.items():
            if set(table) != set(ROLES):
                raise ValueError(f"defaults of {provider!r} must name every role {ROLES}")
        if self.fallback_provider not in self.defaults:
            raise ValueError("fallback_provider has no defaults")
        return self


class SourceRef(_Frozen):
    """Where some fields of a listed model came from (a URL and the date read)."""

    fields: tuple[str, ...]
    url: str
    read_on: str
    note: str = ""


class ModelInfo(_Frozen):
    """One model as :func:`list_models` reports it."""

    id: str
    alias: str | None = None
    display_name: str
    provider: str
    line: str | None = None
    context_window: int | None = None
    max_output: int | None = None
    price_in_per_mtok: float | None = None
    price_out_per_mtok: float | None = None
    source: CatalogSource
    checked_at: str | None = None
    available: bool
    availability_reason: str = ""
    sources: tuple[SourceRef, ...] = ()


class ListingReport(_Frozen):
    """What happened to one provider's live listing."""

    provider: str
    live: bool
    status: Literal["ok", "skipped", "failed", "unsupported"]
    reason: str = ""
    count: int = 0


class ModelCatalog(_Frozen):
    models: tuple[ModelInfo, ...]
    checked_at: str
    reports: tuple[ListingReport, ...]

    def get(self, model_id: str) -> ModelInfo | None:
        return next((m for m in self.models if m.id == model_id), None)


@lru_cache(maxsize=4)
def _load(path: str) -> CatalogData:
    return CatalogData.model_validate(json.loads(Path(path).read_text(encoding="utf-8")))


def load_data(path: Path | str | None = None) -> CatalogData:
    """The validated catalog data file (the packaged one by default)."""
    return _load(str(Path(path) if path is not None else DATA_FILE))


def _check_role(role: str) -> None:
    if role not in ROLES:
        raise ValueError(f"unknown role {role!r}; roles: {', '.join(ROLES)}")


def data_default(provider: str, role: str = "generate") -> str:
    """The data file's default model of ``role`` for ``provider`` (a provider without
    defaults falls back to the data file's fallback provider)."""
    _check_role(role)
    data = load_data()
    table = data.defaults.get(provider) or data.defaults[data.fallback_provider]
    return table[role]


def default_model(settings: Settings, role: str) -> str:
    """The model a flow role runs on: a per-role setting, the run's explicit model, or
    the data file's default for the provider and role."""
    _check_role(role)
    return settings.role(role)[1]


def _availability(settings: Settings, provider: str) -> tuple[bool, str]:
    if provider in _KEYLESS:
        return True, "keyless provider"
    if settings.key_for(provider) is not None:
        return True, "an API key for the provider is configured"
    return False, f"no API key for provider {provider!r} in the settings"


def _info(entry: CatalogEntry, data: CatalogData, settings: Settings,
          extra: tuple[SourceRef, ...] = (), **changes: Any) -> ModelInfo:
    available, reason = _availability(settings, entry.provider)
    refs = tuple(SourceRef(fields=s.fields, url=data.sources[s.ref].url,
                           read_on=data.sources[s.ref].read_on, note=s.note)
                 for s in entry.sources)
    fields = entry.model_dump(exclude={"sources", "notes"})
    fields.update(changes)
    return ModelInfo(**fields, available=available, availability_reason=reason,
                     sources=refs + extra)


def _named_by_settings(settings: Settings) -> list[tuple[str, str]]:
    named: list[tuple[str, str]] = []
    if not getattr(settings, "model_defaulted", False):
        named.append((settings.provider, settings.model))
    for role in ROLES:
        if settings.role_models.get(role):
            named.append(settings.role(role))
    return named


def _anthropic_listing(key: str, http_client: httpx.Client | None) -> list[dict[str, Any]]:
    try:
        import anthropic
    except ImportError as exc:  # pragma: no cover - only without the llm extra
        raise RuntimeError("the live listing needs the anthropic SDK "
                           "(pip install adra[llm])") from exc
    client = anthropic.Anthropic(api_key=key, base_url=_ANTHROPIC_BASE, max_retries=0,
                                 timeout=10.0, http_client=http_client)
    out = []
    for model in client.models.list():
        raw = model.model_dump() if hasattr(model, "model_dump") else dict(model)
        out.append(raw)
    return out


def _merge_live(models: dict[str, ModelInfo], listed: list[dict[str, Any]], provider: str,
                settings: Settings, today: str) -> None:
    for raw in listed:
        model_id = str(raw.get("id") or "")
        if not model_id:
            continue
        api = {"display_name": raw.get("display_name"), "line": raw.get("line"),
               "context_window": raw.get("max_input_tokens"), "max_output": raw.get("max_tokens")}
        api = {k: v for k, v in api.items() if v is not None}
        current = models.get(model_id)
        if current is None:
            available, reason = _availability(settings, provider)
            models[model_id] = ModelInfo(
                id=model_id, display_name=str(api.pop("display_name", model_id)),
                provider=provider, source="api", checked_at=today, available=available,
                availability_reason=reason, **api,
                sources=(SourceRef(fields=("id", "display_name", *sorted(api)),
                                   url=MODELS_API_URL, read_on=today),))
            continue
        changed = {k: v for k, v in api.items() if getattr(current, k) != v}
        if "line" in api:
            changed["line"] = api["line"]
        if not changed:
            models[model_id] = current.model_copy(update={"checked_at": today})
            continue
        ref = SourceRef(fields=tuple(sorted(changed)), url=MODELS_API_URL, read_on=today,
                        note="read from the provider's Models API")
        models[model_id] = current.model_copy(update={
            **changed, "checked_at": today, "sources": (*current.sources, ref)})


def list_models(settings: Settings, provider: str | None = None, live: bool = False, *,
                http_client: httpx.Client | None = None) -> ModelCatalog:
    """The models of the data file (optionally of one provider), the models the settings
    name, and, when ``live`` and a key is configured, the provider's live listing."""
    data = load_data()
    now = datetime.now(UTC)
    today = now.date().isoformat()
    wanted = [provider] if provider else sorted({e.provider for e in data.models})
    models: dict[str, ModelInfo] = {
        e.id: _info(e, data, settings) for e in data.models if e.provider in wanted}
    for prov, model_id in _named_by_settings(settings):
        if prov in wanted and model_id and model_id not in models:
            entry = CatalogEntry(id=model_id, display_name=model_id, provider=prov,
                                 source="config")
            models[model_id] = _info(entry, data, settings)
    reports: list[ListingReport] = []
    for prov in wanted:
        if not live:
            reports.append(ListingReport(provider=prov, live=False, status="skipped",
                                         reason="live listing not requested"))
            continue
        spec = data.providers.get(prov, ProviderSpec())
        if not spec.live_listing:
            reports.append(ListingReport(provider=prov, live=True, status="unsupported",
                                         reason="this provider serves data and config only"))
            continue
        key = settings.key_for(prov)
        if key is None:
            reports.append(ListingReport(provider=prov, live=True, status="skipped",
                                         reason=f"no API key for provider {prov!r} in the "
                                                "settings"))
            continue
        try:
            listed = _anthropic_listing(key.get_secret_value(), http_client)
        except Exception as exc:  # noqa: BLE001 - a failed listing is reported, data kept
            reports.append(ListingReport(provider=prov, live=True, status="failed",
                                         reason=f"{type(exc).__name__}: {exc}"[:300]))
            continue
        _merge_live(models, listed, prov, settings, today)
        reports.append(ListingReport(provider=prov, live=True, status="ok",
                                     count=len(listed)))
    return ModelCatalog(models=tuple(models.values()), checked_at=now.isoformat(),
                        reports=tuple(reports))
