"""Token estimators (ADR-0012).

A selection counts the tokens of every unit it loads with a :class:`TokenEstimator` and
records the estimator's name and method, so a number is never read without knowing what
produced it.

- :class:`CharsPerTokenEstimator` (``chars_per_token_4``), the declared offline default:
  ``ceil(characters / 4)``, the "1 token is approximately 4 characters" rule of thumb for
  English text (OpenAI help article "What are tokens and how to count them?"). It is an
  estimate: Spanish text, code and identifiers tokenize differently, and Anthropic's token
  counting page states that Claude 4.7 and later models produce about 30 % more tokens for
  the same text than earlier models. The ratio is a parameter for a team that measured its
  own.
- :class:`AnthropicTokenEstimator` (``anthropic_count_tokens:<model>``), optional and live:
  the Messages token-counting endpoint (``client.messages.count_tokens``) through the
  ``anthropic`` SDK of the ``llm`` extra, with the key of the settings. Each distinct text is
  counted once (cached by its SHA-256). The count includes the framing of one user message,
  so it slightly over-states a unit, which errs on the safe side of a budget.

:func:`render_unit` is the text a selection loads for a unit and so the text it counts.
"""

from __future__ import annotations

import hashlib
import math
from typing import Any, Protocol, runtime_checkable

from pydantic import SecretStr

from adra.context.models import EstimatorRecord, RuleUnit

OFFLINE_METHOD = ("ceil(characters / {ratio:g}): the rule of thumb of about {ratio:g} "
                  "characters per token for English text; an estimate, not a tokenizer")
LIVE_METHOD = ("Anthropic Messages token counting (POST /v1/messages/count_tokens) of one "
               "user message holding the unit text, model {model}; cached by SHA-256")


def render_unit(rule: RuleUnit) -> str:
    """The text a selection loads for ``rule`` (its title, a blank line, its body)."""
    return f"{rule.title}\n\n{rule.body}"


@runtime_checkable
class TokenEstimator(Protocol):
    """Counts the tokens of a text; ``name`` and ``method`` are recorded on a selection."""

    name: str
    method: str
    live: bool

    def count(self, text: str) -> int: ...


class CharsPerTokenEstimator:
    """``ceil(len(text) / chars_per_token)`` over Unicode code points (offline default)."""

    live = False

    def __init__(self, chars_per_token: float = 4.0) -> None:
        if chars_per_token <= 0:
            raise ValueError("chars_per_token must be positive")
        self.chars_per_token = chars_per_token
        self.name = f"chars_per_token_{chars_per_token:g}"
        self.method = OFFLINE_METHOD.format(ratio=chars_per_token)

    def count(self, text: str) -> int:
        return math.ceil(len(text) / self.chars_per_token) if text else 0


class AnthropicTokenEstimator:
    """Live token counts from the Anthropic token-counting endpoint (needs a key)."""

    live = True

    def __init__(self, api_key: SecretStr | str, model: str, *, client: Any = None) -> None:
        self.model = model
        self.name = f"anthropic_count_tokens:{model}"
        self.method = LIVE_METHOD.format(model=model)
        self._key = api_key if isinstance(api_key, SecretStr) else SecretStr(str(api_key))
        self._client = client
        self._cache: dict[str, int] = {}

    def _get_client(self) -> Any:
        if self._client is None:
            try:
                import anthropic
            except ImportError as exc:  # pragma: no cover - only without the llm extra
                raise RuntimeError("the live token estimator needs the anthropic SDK "
                                   "(pip install adra[llm])") from exc
            self._client = anthropic.Anthropic(api_key=self._key.get_secret_value(),
                                               max_retries=2, timeout=30.0)
        return self._client

    def count(self, text: str) -> int:
        if not text:
            return 0
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if digest not in self._cache:
            response = self._get_client().messages.count_tokens(
                model=self.model, messages=[{"role": "user", "content": text}])
            self._cache[digest] = int(response.input_tokens)
        return self._cache[digest]


def live_estimator(settings: Any, model: str | None = None) -> AnthropicTokenEstimator:
    """The live estimator for ADRA ``settings`` (its Anthropic key; the model defaults to
    the catalog's Anthropic default for the ``generate`` role)."""
    from adra.catalog import data_default

    key = settings.key_for("anthropic")
    if key is None:
        raise ValueError("the live token estimator needs an Anthropic API key in the settings "
                         "(ANTHROPIC_API_KEY)")
    return AnthropicTokenEstimator(key, model or data_default("anthropic", "generate"))


def estimator_record(estimator: TokenEstimator) -> EstimatorRecord:
    return EstimatorRecord(name=estimator.name, method=estimator.method,
                           live=bool(estimator.live))


__all__ = [
    "AnthropicTokenEstimator",
    "CharsPerTokenEstimator",
    "TokenEstimator",
    "estimator_record",
    "live_estimator",
    "render_unit",
]
