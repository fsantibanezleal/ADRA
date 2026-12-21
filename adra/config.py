"""Runtime settings for ADRA.

A :class:`Settings` object is the whole configuration of one run: provider and models,
loop limits, provider keys (secret values), connector credential sources, the command
policy and the record size limits. Nothing inside a run reads or writes ``os.environ``:
:func:`load_settings` reads the environment and an optional ``.env`` file once, into a
snapshot, and builds the object from it. Two runs with two settings objects never see
each other's values, and a key never appears in a ``repr``, an event or a record.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from adra.catalog import data_default
from adra.connectors.credentials import CredentialSource, source_from_spec
from adra.connectors.credentials import env_source as _env_source
from adra.rules_pack import RuleSet, load_packs
from adra.tools.commands import CommandPolicy
from adra.utils import default_client_dir

# Default model ids live in the model catalog data (adra/data/models.json, I-07), one per
# provider and flow role; this name keeps the Anthropic generate default for callers.
DEFAULT_ANTHROPIC_MODEL = data_default("anthropic")

# Built-in providers. Anthropic uses its native SDK; every entry below speaks the
# OpenAI-compatible Chat Completions API, so OpenAI, Groq, xAI, Mistral, DeepSeek,
# OpenRouter, Together AND local servers (Ollama / LM Studio / vLLM) all work; bring
# whatever you have, or run a local model for free. Any other OpenAI-compatible service
# works via ADRA_BASE_URL + ADRA_API_KEY. Each default model comes from the catalog data.
_ENDPOINTS: dict[str, tuple[str, str]] = {
    "openai":     ("https://api.openai.com/v1",      "OPENAI_API_KEY"),
    "groq":       ("https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    "xai":        ("https://api.x.ai/v1",            "XAI_API_KEY"),
    "mistral":    ("https://api.mistral.ai/v1",      "MISTRAL_API_KEY"),
    "deepseek":   ("https://api.deepseek.com/v1",    "DEEPSEEK_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1",   "OPENROUTER_API_KEY"),
    "together":   ("https://api.together.xyz/v1",    "TOGETHER_API_KEY"),
    "ollama":     ("http://localhost:11434/v1",      ""),
}
PROVIDERS: dict[str, dict[str, str]] = {
    name: {"base_url": url, "key_env": key_env, "default_model": data_default(name)}
    for name, (url, key_env) in _ENDPOINTS.items()
}

# Environment variable of each provider key (the native providers included).
KEY_ENV: dict[str, str] = {
    "anthropic": "ANTHROPIC_API_KEY",
    "google": "GOOGLE_API_KEY",
    **{name: info["key_env"] for name, info in PROVIDERS.items() if info["key_env"]},
}

# Auto-detect order when ADRA_PROVIDER is unset: a present key wins; else offline mock.
_AUTODETECT_ORDER = ("anthropic", "openai", "groq", "xai", "mistral", "deepseek", "openrouter", "together")

ROLES: tuple[str, ...] = ("plan", "generate", "critic", "judge", "refute")
CONNECTORS: tuple[str, ...] = ("github", "azure_devops", "databricks")


def default_model(provider: str) -> str:
    """The default model id for a provider (the catalog data's ``generate`` default;
    overridable with ADRA_MODEL). Per-role defaults: :func:`adra.catalog.default_model`."""
    return data_default(provider, "generate")


class Limits(BaseModel):
    """Size and time limits of a run record and its sinks.

    Attributes:
        max_text_chars: Prompts, responses, intake and artifacts are kept in full up to
            this many characters; past it, a prefix plus the full length and SHA-256.
        tool_output_chars: The same limit for tool command output (the command timeout
            is part of the command policy, `Settings.command_policy`).
        sink_drain_timeout_s: How long the end of a run waits for slow event sinks
            before it seals the record (a ``sink_timeout`` note is written).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_text_chars: int = Field(default=65536, ge=0)
    tool_output_chars: int = Field(default=8192, ge=0)
    sink_drain_timeout_s: float = Field(default=10.0, ge=0)


def _data_provider_name(provider: Any) -> str | None:
    """The recordable name of a data provider setting (never its credentials)."""
    if provider is None:
        return None
    if isinstance(provider, dict):
        return str(provider.get("provider", "emulator"))
    return str(getattr(provider, "name", type(provider).__name__))


def _secret(value: str | SecretStr | None) -> SecretStr | None:
    if value is None:
        return None
    secret = value if isinstance(value, SecretStr) else SecretStr(str(value))
    return secret if secret.get_secret_value().strip() else None


@dataclass
class Settings:
    """Resolved configuration for a run."""

    # LLM (the deterministic loop runs offline with NO key; a provider adds the semantic
    # layer). provider: mock | anthropic | openai | groq | xai | mistral | deepseek |
    # openrouter | together | ollama (local) | google. See adra.config.PROVIDERS.
    provider: str = "mock"
    # Empty means "the catalog default": each role then runs on the catalog data's default
    # for the provider and role (model_defaulted records that the model was not chosen).
    model: str = ""
    model_defaulted: bool = field(default=False, repr=False)
    temperature: float = 0.0
    max_tokens: int = 4096
    # Per-role model overrides so one run can orchestrate across providers (e.g. a strong
    # model for the critic/judge, a cheaper/faster one for generation). Value per role is
    # "provider:model" or just "model" (provider inherits the default). Empty => default.
    role_models: dict[str, str] = field(default_factory=dict)

    # Adversarial loop
    max_rounds: int = 3  # generate -> critic -> revise iterations before escalation
    judge_swap_average: bool = True  # evaluate pairwise comparisons in both orders
    # Precision/recall controls for the semantic critic (validated 2026 patterns):
    #   critic_runs > 1  aggregates several independent semantic passes and unions their
    #     candidates (self-consistency; raises recall; empirically up to +43.67% F1).
    #   refute = True    adds a refutation gate: an adversarial "kill mandate" pass tries
    #     to DISPROVE each semantic candidate, and only survivors are kept (raises
    #     precision; the Refute-or-Promote pattern). Deterministic findings (the hard
    #     floor) are never refuted. Both default off so behavior is unchanged unless
    #     enabled; pair `refute` with a cross-family critic (ADRA_MODEL_REFUTE) for the
    #     Cross-Model Critic benefit.
    critic_runs: int = 1
    refute: bool = False

    # Provenance
    runs_dir: Path = field(default_factory=lambda: Path("runs"))

    # Repo context (for deterministic tools); optional.
    repo_path: Path | None = None

    # Active client governance suite (conventions / ADRs / CI standards / cases) the
    # engine grounds on. Defaults to the bundled synthetic client; ADRA_CLIENT_DIR (read
    # once, by load_settings) overrides it and, when it holds a pack.yaml, is also the
    # first rules pack of the run.
    client_dir: Path = field(default_factory=default_client_dir)

    # Rules packs (I-09), merged in order (a later pack wins by id), and directories of
    # standalone playbooks (I-08). Both are read when the settings are built, into
    # ``rules``; a run never reads them again.
    rules_packs: list[Path] = field(default_factory=list)
    playbook_dirs: list[Path] = field(default_factory=list)
    rules: RuleSet | None = field(default=None, repr=False, compare=False)

    # Safety: deterministic tools that mutate or call external services stay off
    # unless explicitly enabled (default is dry-run / read-only). This switch gates the
    # tools that start a command (the CI command, bundle validate, the deprecated
    # sql_probe). A data connector has its own allow_external (its constructor argument or
    # its binding's field; false means no query leaves the machine), and no setting and no
    # environment variable lifts a data connector's read guard (issue 54).
    allow_external_calls: bool = False

    # Provider keys per provider name (secret values; never serialized), plus the key and
    # base URL of a custom OpenAI-compatible endpoint (ADRA_API_KEY / ADRA_BASE_URL).
    api_keys: dict[str, SecretStr] = field(default_factory=dict)
    api_key: SecretStr | None = None
    base_url: str | None = None

    # Credential source per connector (github, azure_devops, databricks). A connector
    # built by a run without an entry here gets no credential (it never falls back to
    # the process environment).
    credentials: dict[str, CredentialSource] = field(default_factory=dict)

    # The DataProvider the data-grounded skills (experiment, data_validation,
    # production_health, cost_review) run their probes through: a provider instance or a
    # connector binding such as {"provider": "emulator"}. None: those skills stop before
    # grounding with DataProviderMissing (an experiment whose probes all carry a fixture
    # replays them instead).
    data_provider: Any = field(default=None, repr=False, compare=False)

    # Which programs a tool may run, where they are found, and the default timeout.
    command_policy: CommandPolicy = field(default_factory=CommandPolicy)

    # Record and sink limits.
    limits: Limits = field(default_factory=Limits)

    def __post_init__(self) -> None:
        self.api_keys = {name: s for name, value in dict(self.api_keys).items()
                         if (s := _secret(value)) is not None}
        self.api_key = _secret(self.api_key)
        self.runs_dir = Path(self.runs_dir)
        if self.repo_path is not None:
            self.repo_path = Path(self.repo_path)
        self.client_dir = Path(self.client_dir)
        if not self.model or self.model_defaulted:
            self.model = data_default(self.provider, "generate")
            self.model_defaulted = True
        self.rules_packs = [Path(p) for p in self.rules_packs]
        self.playbook_dirs = [Path(p) for p in self.playbook_dirs]
        key = tuple(str(p.resolve()) for p in (*self.rules_packs, *self.playbook_dirs))
        if self.rules is None or self.rules.paths != key:
            self.rules = load_packs(self.rules_packs, self.playbook_dirs)

    def _role_default(self, provider: str, role: str) -> str:
        if self.model_defaulted or provider != self.provider:
            return data_default(provider, role)
        return self.model

    def role(self, role: str) -> tuple[str, str]:
        """Resolve (provider, model) for a flow role: 'plan'|'generate'|'critic'|'judge'|'refute'.

        Falls back to the run's provider and its explicit model, or (when no model was
        chosen) the catalog data's default for the provider and role; overridden per role
        via ``role_models`` (``ADRA_MODEL_<ROLE>``), value ``"provider:model"`` or ``"model"``.
        """
        spec = self.role_models.get(role, "")
        if not spec:
            return self.provider, self._role_default(self.provider, role)
        if ":" in spec:
            prov, _, mdl = spec.partition(":")
            prov = prov or self.provider
            return prov, (mdl or self._role_default(prov, role))
        return self.provider, spec

    def model_id(self, role: str) -> str:
        """``provider:model`` string for the given role (for logging / provenance)."""
        prov, mdl = self.role(role)
        return f"{prov}:{mdl}"

    @property
    def offline(self) -> bool:
        return self.provider == "mock"

    def key_for(self, provider: str) -> SecretStr | None:
        """The key of ``provider`` (the custom ``api_key`` serves any OpenAI-compatible
        provider without a key of its own)."""
        key = self.api_keys.get(provider)
        if key is None and provider in PROVIDERS:
            key = self.api_key
        return key

    def snapshot(self) -> Settings:
        """A copy whose dictionaries are independent of this object (taken by a run at
        creation, so a later change by the caller never reaches the run)."""
        return dataclasses.replace(
            self, role_models=dict(self.role_models), api_keys=dict(self.api_keys),
            credentials=dict(self.credentials), rules_packs=list(self.rules_packs),
            playbook_dirs=list(self.playbook_dirs))

    def public_dict(self) -> dict[str, Any]:
        """The settings a run records: everything but secret values and machine paths."""
        return {
            "provider": self.provider,
            "model": self.model,
            "role_models": dict(self.role_models),
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "max_rounds": self.max_rounds,
            "critic_runs": self.critic_runs,
            "refute": self.refute,
            "allow_external_calls": self.allow_external_calls,
            "repo_path_set": self.repo_path is not None,
            "client": self.client_dir.name,
            "model_defaulted": self.model_defaulted,
            "rules_packs": [p.name for p in (self.rules.packs if self.rules else ())],
            "playbook_dirs": len(self.playbook_dirs),
            "base_url_set": self.base_url is not None,
            "api_keys_present": sorted(self.api_keys) + (["custom"] if self.api_key else []),
            "credentials": {name: getattr(src, "name", type(src).__name__)
                            for name, src in sorted(self.credentials.items())},
            "command_policy": self.command_policy.public(),
            "limits": self.limits.model_dump(),
            "data_provider": _data_provider_name(self.data_provider),
        }


def read_dotenv(path: Path) -> dict[str, str]:
    """Parse a ``.env`` file into a dict (no external dependency; the process
    environment is not touched)."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        values[key] = value.strip().strip('"').strip("'")
    return values


def _autodetect_provider(env: Mapping[str, str]) -> str:
    """Pick a provider from whichever API key is present; offline mock if none."""
    for name in _AUTODETECT_ORDER:
        key_env = KEY_ENV.get(name, "")
        if key_env and env.get(key_env, "").strip():
            return name
    return "mock"


def _credentials(env: Mapping[str, str]) -> dict[str, CredentialSource]:
    """One source per connector: ``ADRA_CREDENTIAL_<CONNECTOR>`` (a spec such as
    ``gh-cli``, ``az-cli`` or ``databricks-profile:<name>``) or the environment snapshot."""
    out: dict[str, CredentialSource] = {}
    for connector in CONNECTORS:
        spec = env.get(f"ADRA_CREDENTIAL_{connector.upper()}", "").strip()
        out[connector] = source_from_spec(spec, connector, env) if spec \
            else _env_source(connector, env)
    # Azure Monitor has no token variable: only an explicit spec (``az-cli``) sets a
    # source; without one the connector keeps the Azure SDK's own credential chain.
    if spec := env.get("ADRA_CREDENTIAL_AZURE", "").strip():
        out["azure"] = source_from_spec(spec, "azure", env)
    return out


def load_settings(*, environ: Mapping[str, str] | None = None,
                  dotenv: Path | str | None = ".env", **overrides: Any) -> Settings:
    """Build :class:`Settings` from an environment snapshot plus overrides.

    The snapshot is ``environ`` (a mapping) or a copy of the process environment, laid
    over the ``dotenv`` file when it exists (explicit environment values win). The
    process environment is read once, here, and never written.

    Provider auto-detects: if ``ADRA_PROVIDER`` is unset, the first provider with a
    present API key wins (Anthropic, OpenAI, Groq, xAI, ...); otherwise the offline
    ``mock`` provider. Model defaults per provider unless ``ADRA_MODEL`` is set; per-role
    overrides come from ``ADRA_MODEL_{PLAN,GENERATE,CRITIC,JUDGE,REFUTE}``.
    """
    if environ is None:
        import os

        environ = dict(os.environ)
    env: dict[str, str] = read_dotenv(Path(dotenv)) if dotenv else {}
    env.update(environ)

    def get(name: str, default: str = "") -> str:
        value = env.get(name, "")
        return value.strip() if value.strip() else default

    provider = get("ADRA_PROVIDER") or _autodetect_provider(env)
    role_models = {role: spec for role in ROLES if (spec := get(f"ADRA_MODEL_{role.upper()}"))}
    api_keys = {name: SecretStr(env[var].strip()) for name, var in KEY_ENV.items()
                if env.get(var, "").strip()}
    settings = Settings(
        provider=provider,
        model=get("ADRA_MODEL"),
        temperature=float(get("ADRA_TEMPERATURE", "0.0")),
        max_tokens=int(get("ADRA_MAX_TOKENS", "4096")),
        max_rounds=int(get("ADRA_MAX_ROUNDS", "3")),
        critic_runs=int(get("ADRA_CRITIC_RUNS", "1")),
        refute=get("ADRA_REFUTE", "0") == "1",
        allow_external_calls=get("ADRA_ALLOW_EXTERNAL", "0") == "1",
        role_models=role_models,
        api_keys=api_keys,
        api_key=get("ADRA_API_KEY") or None,
        base_url=get("ADRA_BASE_URL") or None,
        credentials=_credentials(env),
        command_policy=CommandPolicy(search_path=env.get("PATH", ""),
                                     **({"search_pathext": env["PATHEXT"]}
                                        if env.get("PATHEXT") else {})),
    )
    client_pack: Path | None = None
    if get("ADRA_CLIENT_DIR"):
        settings.client_dir = Path(get("ADRA_CLIENT_DIR"))
        # The client directory is one more pack path when it holds a pack manifest; a
        # suite without one stays a standards suite only (load_standard reads it).
        if not settings.client_dir.exists() or (settings.client_dir / "pack.yaml").is_file():
            client_pack = settings.client_dir
    if get("ADRA_REPO_PATH"):
        settings.repo_path = Path(get("ADRA_REPO_PATH"))
    if get("ADRA_RUNS_DIR"):
        settings.runs_dir = Path(get("ADRA_RUNS_DIR"))
    for key, value in overrides.items():
        if not hasattr(settings, key) or key in ("rules", "model_defaulted"):
            raise TypeError(f"unknown setting {key!r}")
        setattr(settings, key, value)
        if key == "model":
            settings.model_defaulted = not value
    if client_pack is not None:
        packs = [Path(p) for p in settings.rules_packs]
        if all(p.resolve() != client_pack.resolve() for p in packs):
            settings.rules_packs = [client_pack, *packs]
    settings.__post_init__()
    return settings
