"""LLM layer · the house standard: pydantic-ai over a `provider:model` seam (ADR-0007
lane-c, ADR-0053), multi-provider/agnostic, with a deterministic offline fallback (ADR-0052).

- Real providers go through **pydantic-ai** (`Agent`): `anthropic` / `openai` / `groq` /
  `google` natively, and the OpenAI-compatible long tail (`mistral` / `xai` / `deepseek` /
  `openrouter` / `together` / local `ollama`) via an OpenAI-compatible base URL, the same
  LiteLLM-class seam. Models are `provider:model` strings chosen by settings (ADR-0053).
- `mock` is the deterministic, keyless fallback so the engine + tests run offline; nothing
  here is tied to a model version (the `temperature`/params are pydantic-ai's concern).

Every provider object is built with the key of the run's own :class:`~adra.config.Settings`
(never from the process environment), so two concurrent runs with two keys stay apart. A
provider without a key in the settings falls back to the offline mock, and the run says
so. :func:`invoke_text` is the one call site: it honors a cancel request of the current
run before and after the call and records a ``model.call`` event with the full prompt,
the response, the duration and the token usage when the provider reports it.
"""

from __future__ import annotations

import json
import re
import time
from typing import TYPE_CHECKING

from pydantic import SecretStr

from adra import runtime
from adra.config import KEY_ENV, PROVIDERS, ROLES, Settings
from adra.events import ModelCallPayload, TextBlob, Usage
from adra.health import Health, http_status_health, timed, unavailable
from adra.nodes import Node

if TYPE_CHECKING:
    import httpx

_NODE_TAG = re.compile(r"\[\[ADRA-NODE:([a-z_]+)\]\]")

# pydantic-ai native providers; every other provider goes through an OpenAI-compatible base.
_NATIVE = ("anthropic", "openai", "groq", "google")
# Providers that run without a key (local servers, the offline mock).
_KEYLESS = ("mock", "ollama")

_ANTHROPIC_API = "https://api.anthropic.com/v1"
_GOOGLE_API = "https://generativelanguage.googleapis.com/v1beta"

# Canned, node-keyed responses for the deterministic offline mock. They are merged with the
# deterministic tool findings (the real substance) by each skill, so the offline demo stays honest.
_CANNED: dict[Node, str] = {
    Node.PLAN: json.dumps({"ok": True, "note": "classify intake, select grounding tools"}),
    Node.CODE_REVIEW: json.dumps({
        "summary": "Offline review: deterministic findings carry the verdict; connect a "
                   "provider for semantic findings (e.g. swallowed errors, contract drift).",
        "semantic_findings": [],
    }),
    Node.PR_EVAL: json.dumps({
        "verdict": "changes-requested",
        "summary": "Offline PR evaluation; see deterministic grounding for blockers.",
    }),
    Node.EXPERIMENT: json.dumps({
        "title": "Offline experiment",
        "hypotheses": [{"id": "H1", "hypothesis": "The reported anomaly is real in prod.",
                        "probability": "medium", "impact": "high", "probe": "01_reproduce.sql"}],
        "design": "Run probes in prod and dev, persist runs/*.json, then synthesize.",
        "synthesis": "Conclude only what the probe rows support.",
    }),
    # The offline planner proposes no probe of its own: the intake's probes are the experiment.
    Node.PROBE_PLAN: json.dumps({"probes": []}),
    Node.IMPROVE: json.dumps({
        "proposal": "Minimum-functional change: keep only what advances the result.",
        "rationale": "Prune filler even if copied from the standard; validate with the exact CI command.",
        "minimal_change": "(diff sketch)", "dead_code_removed": [], "validation_command": "",
    }),
    Node.DOCUMENT: "## Generated documentation (offline)\n\nRendered from the run record; "
                   "connect a provider for richer prose. Structure and evidence come from the "
                   "provenance log either way.",
    Node.DECIDE: json.dumps({
        "problem": "Offline route analysis.",
        "routes": [
            {"name": "Route A · scoped change", "summary": "change only the owning repo",
             "effort": "low", "blast_radius": "low (single repo)", "reversibility": "high",
             "risk": "low", "precedent": "sibling pattern in the repo"},
            {"name": "Route B · shared template", "summary": "edit the shared ndp-ci template",
             "effort": "low", "blast_radius": "high (every consumer)", "reversibility": "low",
             "risk": "high", "precedent": "none"}],
        "recommendation": "Route A",
        "rationale": "Smallest reversible scope, justified against an existing precedent (ADR-0008).",
        "open_question": "Confirm no other consumer needs the same cadence.",
        "decision_owner": "human"}),
    Node.PLAYBOOK: json.dumps({
        "summary": "Offline playbook run: deterministic findings carry the verdict; connect "
                   "a provider for semantic findings.",
        "semantic_findings": [],
    }),
    Node.CRITIC: json.dumps({"clean": True, "blocking": [],
                             "notes": "Offline critic defers to the deterministic red-team checklist."}),
    Node.JUDGE: json.dumps({"scores": {}, "notes": "offline rubric judge"}),
}


class ChatModel:
    """Minimal chat-model seam: one system + user turn returns text. Decouples the engine
    from the concrete LLM framework (pydantic-ai) behind it."""

    model_id: str = ""

    def generate(self, system: str, user: str) -> str:  # pragma: no cover - interface
        raise NotImplementedError

    def generate_with_usage(self, system: str, user: str) -> tuple[str, Usage | None]:
        """The response and the token usage of one call (``None`` when not reported)."""
        return self.generate(system, user), None

    def health(self) -> Health:
        """Whether the model can be called; the base seam has no probe."""
        return Health(target=self.model_id or type(self).__name__, status="ok",
                      reason="no probe for this model")


class MockChatModel(ChatModel):
    """Deterministic offline chat model for keyless runs and tests (ADR-0052 fallback)."""

    model_id = "mock"

    def generate(self, system: str, user: str) -> str:
        match = _NODE_TAG.search(system) or _NODE_TAG.search(user)
        node = Node(match.group(1)) if match else Node.CODE_REVIEW
        return _CANNED.get(node, _CANNED[Node.CODE_REVIEW])

    def health(self) -> Health:
        return Health(target="mock", status="ok", reason="offline mock provider", latency_ms=0.0)


def _plain(secret: SecretStr | str | None) -> str | None:
    if secret is None:
        return None
    return secret.get_secret_value() if isinstance(secret, SecretStr) else str(secret)


class PydanticAIChatModel(ChatModel):
    """Real provider via **pydantic-ai** (ADR-0007 lane-c). The provider object is built
    with the given key and base URL; nothing is read from the process environment."""

    def __init__(self, provider: str, model: str, max_tokens: int, *,
                 api_key: SecretStr | str | None = None, base_url: str | None = None) -> None:
        try:
            from pydantic_ai import Agent
        except ImportError as exc:  # pragma: no cover - only when extra missing
            raise RuntimeError(
                "real providers require `pip install adra[llm]` (pydantic-ai)."
            ) from exc
        self.provider = provider
        self.model_id = f"{provider}:{model}"
        # Forward max_tokens via pydantic-ai ModelSettings (dict form = version-robust).
        # temperature is deliberately NOT pinned: some current models reject a non-default
        # temperature, so we leave it to the model default and stay model-version-agnostic
        # (ADR-0007: the seam pins no version-specific parameter).
        self._agent = Agent(self._model(provider, model, _plain(api_key), base_url),
                            retries=1, model_settings={"max_tokens": max_tokens})

    @staticmethod
    def _model(provider: str, model: str, api_key: str | None, base_url: str | None):
        if provider == "anthropic":
            from pydantic_ai.models.anthropic import AnthropicModel
            from pydantic_ai.providers.anthropic import AnthropicProvider
            return AnthropicModel(model, provider=AnthropicProvider(api_key=api_key))
        if provider == "groq":
            from pydantic_ai.models.groq import GroqModel
            from pydantic_ai.providers.groq import GroqProvider
            return GroqModel(model, provider=GroqProvider(api_key=api_key))
        if provider == "google":
            from pydantic_ai.models.google import GoogleModel
            from pydantic_ai.providers.google import GoogleProvider
            return GoogleModel(model, provider=GoogleProvider(api_key=api_key))
        info = PROVIDERS.get(provider)
        if info is None:
            known = ", ".join(["mock", *_NATIVE, *PROVIDERS])
            raise RuntimeError(f"unknown provider {provider!r}; known: {known}")
        # OpenAI itself and the OpenAI-compatible base (mistral / xai / deepseek /
        # openrouter / together / local ollama).
        from pydantic_ai.models.openai import OpenAIChatModel
        from pydantic_ai.providers.openai import OpenAIProvider
        return OpenAIChatModel(model, provider=OpenAIProvider(
            base_url=base_url or info["base_url"], api_key=api_key or "not-needed"))

    def generate(self, system: str, user: str) -> str:
        return self.generate_with_usage(system, user)[0]

    def generate_with_usage(self, system: str, user: str) -> tuple[str, Usage | None]:
        # System carries the node tag + role rules; pass it ahead of the user turn so the
        # adapter stays framework-version-agnostic (no per-call system_prompt API).
        result = self._agent.run_sync(f"{system}\n\n---\n\n{user}")
        text = str(getattr(result, "output", "") or "")
        usage = None
        try:
            raw = result.usage()
            usage = Usage(input_tokens=getattr(raw, "input_tokens", None),
                          output_tokens=getattr(raw, "output_tokens", None),
                          total_tokens=getattr(raw, "total_tokens", None),
                          requests=getattr(raw, "requests", None))
        except (AttributeError, TypeError, ValueError):
            usage = None
        return text, usage


def needs_key(provider: str) -> bool:
    return provider not in _KEYLESS


def make_chat_model_for(provider: str, model: str, temperature: float, max_tokens: int,
                        settings: Settings | None = None) -> ChatModel:
    """Build a :class:`ChatModel` for an explicit provider + model.

    ``mock`` is the deterministic offline fallback; every real provider goes through
    pydantic-ai with the key of ``settings`` (when given).
    """
    if provider == "mock":
        return MockChatModel()
    key = settings.key_for(provider) if settings is not None else None
    base_url = settings.base_url if settings is not None and provider in PROVIDERS else None
    return PydanticAIChatModel(provider, model, max_tokens, api_key=key, base_url=base_url)


def make_chat_model(settings: Settings) -> ChatModel:
    """Build the default chat model for ``settings`` (provider + model)."""
    return make_chat_model_for(
        settings.provider, settings.model, settings.temperature, settings.max_tokens, settings)


def effective_role(settings: Settings, role: str) -> tuple[str, str]:
    """``(provider, model)`` a role runs on: the configured one, or the offline mock when
    that provider needs a key the settings do not hold."""
    provider, model = settings.role(role)
    if needs_key(provider) and settings.key_for(provider) is None:
        return "mock", model
    return provider, model


class ModelRouter:
    """Resolve a :class:`ChatModel` per flow role so one run can orchestrate across providers:
    a strong model for the critic/judge, a cheaper/faster one for generation. Cached by
    ``(provider, model)``; built from the router's own settings (keys included).
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._cache: dict[tuple[str, str], ChatModel] = {}

    def for_role(self, role: str) -> ChatModel:
        key = effective_role(self.settings, role)
        if key not in self._cache:
            built = make_chat_model_for(
                key[0], key[1], self.settings.temperature, self.settings.max_tokens,
                self.settings)
            if not getattr(built, "model_id", "") or isinstance(built, MockChatModel):
                built.model_id = f"{key[0]}:{key[1]}"
            self._cache[key] = built
        return self._cache[key]

    def model_id(self, role: str) -> str:
        provider, model = effective_role(self.settings, role)
        return f"{provider}:{model}"

    def build_all(self) -> tuple[dict[str, ChatModel], dict[str, str]]:
        """Every role's model and its ``provider:model`` id (built eagerly)."""
        return ({role: self.for_role(role) for role in ROLES},
                {role: self.model_id(role) for role in ROLES})


def provider_health(settings: Settings, provider: str | None = None, *,
                    client: httpx.Client | None = None, timeout_s: float = 5.0) -> Health:
    """Probe a model provider without a billable call: list its models with the key of
    ``settings`` (``GET /models``). ``mock`` is always ``ok``; a provider without a key in
    the settings is ``unavailable`` without a request."""
    provider = provider or settings.provider
    target = f"provider:{provider}"
    if provider == "mock":
        return Health(target=target, status="ok", reason="offline mock provider",
                      latency_ms=0.0)
    key = settings.key_for(provider)
    if needs_key(provider) and key is None:
        return unavailable(target, f"no API key for provider {provider!r} in the run "
                                   f"settings (set {KEY_ENV.get(provider, 'ADRA_API_KEY')})")
    secret = key.get_secret_value() if key is not None else ""
    if provider == "anthropic":
        url, headers = f"{_ANTHROPIC_API}/models", {"x-api-key": secret,
                                                     "anthropic-version": "2023-06-01"}
    elif provider == "google":
        url, headers = f"{_GOOGLE_API}/models", {"x-goog-api-key": secret}
    elif provider in PROVIDERS:
        base = (settings.base_url or PROVIDERS[provider]["base_url"]).rstrip("/")
        url = f"{base}/models"
        headers = {"Authorization": f"Bearer {secret}"} if secret else {}
    else:
        return unavailable(target, f"unknown provider {provider!r}")

    def probe() -> tuple[str, str]:
        import httpx

        owned = client is None
        http = client or httpx.Client(timeout=timeout_s)
        try:
            response = http.get(url, headers=headers)
        finally:
            if owned:
                http.close()
        return http_status_health(response.status_code, f"{provider} model list")

    return timed(target, probe)


def invoke_text(model: ChatModel, system: str, user: str, node: Node) -> str:
    """Invoke ``model`` with a system+user turn tagged for the offline mock.

    Inside a run: a pending cancel is honored before the call and right after it returns,
    and a ``model.call`` event records the full prompt and response (or their SHA-256 past
    the run's size limit), the duration and the token usage.
    """
    tagged = f"{system}\n\n[[ADRA-NODE:{node.value}]]"
    ctx = runtime.current()
    if ctx is None:
        return model.generate(tagged, user)
    ctx.check_cancel()
    limit = ctx.settings.limits.max_text_chars
    started = time.perf_counter()
    text: str | None = None
    usage: Usage | None = None
    error: str | None = None
    try:
        text, usage = model.generate_with_usage(tagged, user)
        text = "" if text is None else str(text)
        return text
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        model_id = getattr(model, "model_id", "") or type(model).__name__
        ctx.emit("model.call", ModelCallPayload(
            node=node.value, model=model_id,
            duration_ms=(time.perf_counter() - started) * 1000.0,
            system=TextBlob.of(tagged, limit), user=TextBlob.of(user, limit),
            response=TextBlob.of(text, limit) if text is not None else None,
            usage=usage, error=error))
        if error is None:
            ctx.check_cancel()


__all__: list[str] = [
    "ChatModel",
    "MockChatModel",
    "ModelRouter",
    "PydanticAIChatModel",
    "effective_role",
    "invoke_text",
    "make_chat_model",
    "make_chat_model_for",
    "provider_health",
]
