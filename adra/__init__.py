"""ADRA · Adversarial Dev Review Agent.

A client-agnostic, deterministic-first, adversarial-validation engine that supports the
software lifecycle. It formalizes six capabilities a team runs informally under
adversarial human direction:

    code_review | pr_eval | experiment | improve | document | decide

The design spine is *adversarial validation*: every generated artifact is passed through
a blocking, tool-grounded adversarial critic before it is accepted, and every run emits
an immutable provenance record (the deep change history). Deterministic tools
(git / CI / SQL / static analysis) are ground truth; the LLM only adds what tools cannot
settle. Connectors (GitHub / Azure DevOps / Databricks / Azure) and a self-contained
offline emulator sit behind one Protocol, so the same engine runs against a real
platform or a synthetic one.

The package runs offline with a deterministic ``mock`` provider (no API key required)
and switches to a real provider (e.g. Anthropic Claude) when its key is present.

The run API (:mod:`adra.run`) lets an application drive runs: typed live events
(:mod:`adra.events`, contract ``adra-run``), a handle with status and cancel, an
incremental record, and per-run settings.
"""

from adra._version import resolve_version
from adra.config import Limits, Settings, load_settings
from adra.orchestrator import Orchestrator
from adra.run import (
    PullRequestSource,
    RunHandle,
    RunResult,
    RunStore,
    run_skill,
    start_run,
    start_run_sync,
)
from adra.state import CriticVerdict, Finding, RunState, Severity, ToolResult

__all__ = [
    "CriticVerdict",
    "Finding",
    "Limits",
    "Orchestrator",
    "PullRequestSource",
    "RunHandle",
    "RunResult",
    "RunState",
    "RunStore",
    "Settings",
    "Severity",
    "ToolResult",
    "load_settings",
    "run_skill",
    "start_run",
    "start_run_sync",
]

# PEP 440 version of the installed distribution (the VERSION file is the fallback for an
# uninstalled source tree; its display form is X.XX.XXX).
__version__ = resolve_version()
