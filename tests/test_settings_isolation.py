"""I-05: per-run settings. ``load_settings`` reads the environment and ``.env`` only to
build a :class:`Settings`; nothing inside a run reads or writes ``os.environ`` (the
autouse ``environ_guard`` fixture enforces it for the whole suite); keys are secret
values that are never serialized; two concurrent runs never see each other's settings."""

from __future__ import annotations

import json
import os
import threading

import pytest
from _helpers import make_settings, read_record
from pydantic import SecretStr

from adra.config import Settings, load_settings
from adra.llm import MockChatModel

FAKE_A = "sk-fake-run-a-0123456789"
FAKE_B = "sk-fake-run-b-9876543210"


def test_load_settings_reads_dotenv_without_writing_os_environ(tmp_path) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text("ADRA_MAX_ROUNDS=5\nADRA_TEST_ONLY_MARKER=from-dotenv\n"
                      "ADRA_PROVIDER=mock\n", encoding="utf-8")
    settings = load_settings(dotenv=dotenv, environ={})
    assert settings.max_rounds == 5
    assert "ADRA_TEST_ONLY_MARKER" not in os.environ
    # an explicit environment value wins over .env
    settings = load_settings(dotenv=dotenv, environ={"ADRA_MAX_ROUNDS": "7"})
    assert settings.max_rounds == 7


def test_keys_are_secret_values_never_serialized() -> None:
    settings = load_settings(dotenv=None, environ={
        "ADRA_PROVIDER": "mock", "ANTHROPIC_API_KEY": FAKE_A, "GITHUB_TOKEN": FAKE_B})
    key = settings.key_for("anthropic")
    assert isinstance(key, SecretStr) and key.get_secret_value() == FAKE_A
    public = json.dumps(settings.public_dict())
    for text in (repr(settings), str(settings), public):
        assert FAKE_A not in text and FAKE_B not in text
    assert "anthropic" in settings.public_dict()["api_keys_present"]
    # the GitHub token is a credential source built from the snapshot, not a process read
    cred = settings.credentials["github"].resolve()
    assert cred is not None and cred.secret.get_secret_value() == FAKE_B


def test_plain_string_keys_are_wrapped_as_secrets() -> None:
    settings = Settings(api_keys={"openai": FAKE_A}, api_key=FAKE_B)
    assert isinstance(settings.api_keys["openai"], SecretStr)
    assert isinstance(settings.api_key, SecretStr)
    assert FAKE_A not in repr(settings) and FAKE_B not in repr(settings)


def test_autodetect_uses_the_snapshot_only() -> None:
    assert load_settings(dotenv=None, environ={"GROQ_API_KEY": FAKE_A}).provider == "groq"
    assert load_settings(dotenv=None, environ={}).provider == "mock"


class _Gated(MockChatModel):
    """Offline mock whose first model call waits until both runs are inside one."""

    def __init__(self, barrier: threading.Barrier, model_id: str) -> None:
        self.barrier = barrier
        self.model_id = model_id
        self._waited = False

    def generate(self, system: str, user: str) -> str:
        if not self._waited:
            self._waited = True
            self.barrier.wait(timeout=20)
        return super().generate(system, user)


def test_two_concurrent_mock_runs_keep_their_own_settings(tmp_path) -> None:
    from adra.run import start_run_sync

    barrier = threading.Barrier(2)
    sa = make_settings(tmp_path / "a", model="model-a", max_rounds=1,
                       api_keys={"anthropic": FAKE_A})
    sb = make_settings(tmp_path / "b", model="model-b", max_rounds=2,
                       api_keys={"anthropic": FAKE_B})
    ha = start_run_sync("improve", {"context": "a"}, settings=sa, model=_Gated(barrier, "m:a"))
    hb = start_run_sync("improve", {"context": "b"}, settings=sb, model=_Gated(barrier, "m:b"))
    ra, rb = ha.result(timeout=60), hb.result(timeout=60)
    assert ra.status == rb.status == "accepted"
    started_a, started_b = ha.snapshot()[0].payload, hb.snapshot()[0].payload
    assert started_a.model == "model-a" and started_a.settings["max_rounds"] == 1
    assert started_b.model == "model-b" and started_b.settings["max_rounds"] == 2
    assert started_a.models["generate"] == "m:a" and started_b.models["generate"] == "m:b"
    for handle in (ha, hb):
        raw = handle.record_path.read_bytes() + handle.summary_path.read_bytes()
        assert FAKE_A.encode() not in raw and FAKE_B.encode() not in raw


def test_concurrent_runs_route_each_key_to_its_own_provider(tmp_path, monkeypatch) -> None:
    """Two runs on two providers with two keys: each model is built from its own run's
    settings object (a recording stand-in replaces the pydantic-ai adapter, so no
    network call happens)."""
    from adra import llm
    from adra.run import start_run_sync

    barrier = threading.Barrier(2)
    built: list[dict] = []
    lock = threading.Lock()

    class Recording(MockChatModel):
        def __init__(self, provider, model, max_tokens, *, api_key=None, base_url=None):
            self.provider = provider
            self.model_id = f"{provider}:{model}"
            self.api_key = api_key
            self._waited = False
            with lock:
                built.append({"provider": provider, "key": api_key.get_secret_value()})

        def generate(self, system, user):
            if not self._waited:
                self._waited = True
                barrier.wait(timeout=20)
            return super().generate(system, user)

    monkeypatch.setattr(llm, "PydanticAIChatModel", Recording)
    sa = make_settings(tmp_path / "a", provider="openai", model="gpt-x",
                       api_keys={"openai": FAKE_A, "groq": FAKE_B})
    sb = make_settings(tmp_path / "b", provider="groq", model="llama-x",
                       api_keys={"groq": FAKE_B})
    ha = start_run_sync("improve", {"context": "a"}, settings=sa)
    hb = start_run_sync("improve", {"context": "b"}, settings=sb)
    ra, rb = ha.result(timeout=60), hb.result(timeout=60)
    assert ra.status == rb.status == "accepted", (ra.error, rb.error)
    assert {"provider": "openai", "key": FAKE_A} in built
    assert {"provider": "groq", "key": FAKE_B} in built
    assert all((b["provider"], b["key"]) in {("openai", FAKE_A), ("groq", FAKE_B)}
               for b in built)
    assert ha.snapshot()[0].payload.provider == "openai"
    assert hb.snapshot()[0].payload.provider == "groq"
    for handle in (ha, hb):
        events, _, _, raw = read_record(handle.record_path)
        assert FAKE_A.encode() not in raw and FAKE_B.encode() not in raw
        assert events[0]["payload"]["settings"]["api_keys_present"]


def test_the_environ_guard_catches_an_access_inside_a_run(tmp_path, environ_guard) -> None:
    """Shows the guard is live, so the suite passing means no engine code touched the
    environment during a run."""
    from adra.run import run_skill

    class Peeking(MockChatModel):
        def generate(self, system, user):
            os.environ.get("HOME")
            return super().generate(system, user)

    result = run_skill("improve", {"context": "x"}, settings=make_settings(tmp_path),
                       model=Peeking())
    assert result.status == "failed"
    assert environ_guard.violations and environ_guard.violations[0][1] == "get"
    environ_guard.violations.clear()


def test_settings_are_snapshotted_per_run(tmp_path) -> None:
    from adra.run import start_run_sync

    settings = make_settings(tmp_path, max_rounds=1)
    handle = start_run_sync("improve", {"context": "x"}, settings=settings, start=False)
    settings.max_rounds = 9  # a later change by the caller does not leak into the run
    handle.start()
    handle.result(timeout=30)
    assert handle.snapshot()[0].payload.settings["max_rounds"] == 1


def test_a_provider_without_a_key_runs_on_the_mock_and_says_so(tmp_path) -> None:
    from adra.run import start_run_sync

    handle = start_run_sync("improve", {"context": "x"},
                            settings=make_settings(tmp_path, provider="openai", model="gpt-x"))
    result = handle.result(timeout=30)
    assert result.status == "accepted"
    started = handle.snapshot()[0].payload
    assert started.provider == "mock"
    assert started.settings["provider_requested"] == "openai"
    assert all(model_id.startswith("mock:") for model_id in started.models.values())


@pytest.mark.parametrize("bad", ["", "   "])
def test_empty_keys_are_ignored(bad) -> None:
    settings = load_settings(dotenv=None, environ={"OPENAI_API_KEY": bad})
    assert settings.provider == "mock" and settings.key_for("openai") is None
