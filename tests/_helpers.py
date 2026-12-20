"""Test helpers shared by the run API tests (offline, no key, no network)."""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from pathlib import Path

from adra.config import Settings
from adra.llm import ChatModel, MockChatModel

REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = REPO_ROOT / "docs" / "contracts" / "adra-run.schema.json"
EXAMPLES_DIR = REPO_ROOT / "docs" / "contracts" / "examples"

_NODE_TAG = re.compile(r"\[\[ADRA-NODE:([a-z_]+)\]\]")


def node_of(system: str, user: str = "") -> str:
    """The node tag of one model call (``generate`` calls carry the skill name)."""
    match = _NODE_TAG.search(system) or _NODE_TAG.search(user)
    return match.group(1) if match else ""


def make_settings(tmp_path: Path, **overrides) -> Settings:
    """Offline settings writing records under ``tmp_path/runs``."""
    return Settings(**{"provider": "mock", "runs_dir": tmp_path / "runs", **overrides})


PACK_EXAMPLES_DIR = REPO_ROOT / "docs" / "contracts" / "examples" / "packs"
PACK_SCHEMA_PATH = REPO_ROOT / "docs" / "contracts" / "adra-rules-pack.schema.json"


def write_pack(root: Path, name: str, files: dict[str, str] | None = None,
               version: str = "1.0.0", manifest: bool = True) -> Path:
    """Write a rules pack directory ``root/name`` with ``pack.yaml`` and ``files``
    (relative path -> text) and return its path."""
    pack = root / name
    pack.mkdir(parents=True, exist_ok=True)
    if manifest:
        (pack / "pack.yaml").write_text(
            f"name: {name}\nversion: {version}\ndescription: test pack {name}\n",
            encoding="utf-8")
    for rel, text in (files or {}).items():
        path = pack / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return pack


def events_of(result, event_type: str) -> list:
    """The events of one type from a finished run's record."""
    from adra.run import RunStore

    events = RunStore(result.record_path.parent).open(result.run_id).snapshot()
    return [ev for ev in events if ev.type == event_type]


class ScriptedModel(ChatModel):
    """Returns queued responses per node tag; falls back to the offline mock answer.

    It is not a :class:`MockChatModel`, so the loop treats it as a configured provider
    (the model-backed revise path).
    """

    model_id = "test:scripted"

    def __init__(self, responses: dict[str, list[str]] | None = None) -> None:
        self._responses = {k: list(v) for k, v in (responses or {}).items()}
        self._mock = MockChatModel()
        self.calls: list[tuple[str, str, str]] = []
        self._lock = threading.Lock()

    def generate(self, system: str, user: str) -> str:
        node = node_of(system, user)
        with self._lock:
            self.calls.append((node, system, user))
            queue = self._responses.get(node)
            if queue:
                return queue.pop(0)
        return self._mock.generate(system, user)

    def nodes(self) -> list[str]:
        return [c[0] for c in self.calls]


class BlockingModel(MockChatModel):
    """Offline mock that blocks inside the first call for ``node`` until released."""

    model_id = "test:blocking"

    def __init__(self, node: str) -> None:
        self.node = node
        self.entered = threading.Event()
        self.release = threading.Event()

    def generate(self, system: str, user: str) -> str:
        if node_of(system, user) == self.node and not self.entered.is_set():
            self.entered.set()
            self.release.wait(30)
        return super().generate(system, user)


class RaisingModel(MockChatModel):
    """Offline mock that raises at ``node``."""

    model_id = "test:raising"

    def __init__(self, node: str, message: str = "boom") -> None:
        self.node = node
        self.message = message

    def generate(self, system: str, user: str) -> str:
        if node_of(system, user) == self.node:
            raise RuntimeError(self.message)
        return super().generate(system, user)


def read_record(path: Path) -> tuple[list[dict], list[dict], dict | None, bytes]:
    """Split a record file into (event dicts, note dicts, seal dict or None, raw bytes)."""
    raw = path.read_bytes()
    events, notes, seal = [], [], None
    for line in raw.decode("utf-8").splitlines():
        if not line.strip():
            continue
        obj = json.loads(line)
        if obj["type"] == "record.note":
            notes.append(obj)
        elif obj["type"] == "record.seal":
            seal = obj
        else:
            events.append(obj)
    return events, notes, seal, raw


def load_schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def pid_alive(pid: int) -> bool:
    """True while process ``pid`` runs (no signal is sent to it)."""
    if sys.platform == "win32":
        import ctypes

        synchronize, query = 0x00100000, 0x1000
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(synchronize | query, False, pid)
        if not handle:
            return False
        try:
            return kernel32.WaitForSingleObject(handle, 0) == 0x102  # WAIT_TIMEOUT
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # a zombie child of ours counts as gone
        waited, _ = os.waitpid(pid, os.WNOHANG)
        return waited == 0
    except ChildProcessError:
        return True


def wait_until(predicate, timeout: float = 20.0, step: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return predicate()


def write_stub(folder: Path, name: str, stdout: str = "", code: int = 0, stderr: str = "",
               read_stdin: bool = False) -> Path:
    """Write a fake CLI executable named ``name`` into ``folder`` and return its path.

    ``stdout`` and ``stderr`` must not contain shell metacharacters.
    """
    folder.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        lines = ["@echo off"]
        if read_stdin:
            lines.append("set /p ADRA_STUB_IN=")
        lines += [f"echo {line}" for line in stdout.splitlines()]
        lines += [f"echo {line} 1>&2" for line in stderr.splitlines()]
        lines.append(f"exit /b {code}")
        path = folder / f"{name}.cmd"
        path.write_text("\r\n".join(lines) + "\r\n", encoding="ascii")
        return path
    lines = ["#!/bin/sh"]
    if read_stdin:
        lines.append("read ADRA_STUB_IN")
    lines += [f"printf '%s\\n' '{line}'" for line in stdout.splitlines()]
    lines += [f"printf '%s\\n' '{line}' 1>&2" for line in stderr.splitlines()]
    lines.append(f"exit {code}")
    path = folder / name
    path.write_text("\n".join(lines) + "\n", encoding="ascii")
    path.chmod(0o755)
    return path
