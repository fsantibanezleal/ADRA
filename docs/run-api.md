# Run API

The run API lets an application start an ADRA run, follow it event by event, cancel it,
and re-open it later from its record. It lives in `adra.run`; the event contract it
emits is `adra-run` 1.2.0, owned by `adra/events.py` (1.1.0, 2026-12-17, adds optional
fields only: `run.started.rules` and `skill_origin`, `critic.verdict.filtered` and `impact` on
every finding; a 1.0.0 record still validates). 1.2.0 (2026-12-17, issue 40, additive):
`FindingRecord.fingerprint`, and on `run.decided` the final `findings`, the review's draft
comments (`drafts`), the re-review buckets (`re_review`) and the proposed `page_set`; see
[data-contract/06_pull-requests-and-publishing.md](data-contract/06_pull-requests-and-publishing.md).
A posted draft is recorded in the sidecar `<runs_dir>/posts/<run_id>.jsonl`, never in the
sealed record.

## Starting a run

| Call | Returns | Use |
|---|---|---|
| `await start_run(skill, intake=None, *, settings, source, on_event, model, run_id, start=True)` | `RunHandle` | from async code; the run executes on its own thread, the event loop is never blocked |
| `start_run_sync(...)` (same arguments) | `RunHandle` | from sync code; `start=False` returns a queued handle |
| `run_skill(...)` (same arguments, plus `timeout`) | `RunResult` | run to the end; a failure is a result with `status == "failed"`, never an exception |
| `RunStore(root).start(skill, intake, settings=...)` | `RunHandle` | start a run whose record lives in `root` |
| `Orchestrator(settings).run(skill, intake)` | `(RunState, RunRecord)` | the earlier entry point, now built on the handle; it re-raises a failure |

`intake` is the skill's input dict. `source=PullRequestSource(number, binding=... | provider=...,
ci_command=...)` takes the intake from a pull request instead (skills `code_review` and
`pr_eval`), through a connector built with the run's own credential sources. `on_event`
is a callable (sync or async) or a list of them. `model` fixes one chat model for every
role (tests, single-model runs). An unknown skill (the message lists the available ones),
a source for a skill that takes none, an invalid rules pack or playbook, or an unsafe or
reused `run_id` raises `ValueError` before any handle or record exists. The skill name may be
a built-in, a skill registered through the `adra.skills` entry points or `register_skill`,
or a playbook from `Settings.rules_packs` or `Settings.playbook_dirs`.

## The handle

| Member | Meaning |
|---|---|
| `id` | the run id, `YYYYmmdd-HHMMSS-<10 hex>` in UTC (sortable, unique) |
| `status` | `queued`, `running`, `accepted`, `escalated`, `failed` or `cancelled` |
| `start()` | start the worker thread (a no-op once started or cancelled) |
| `cancel()` | see [Cancel](#cancel); returns the status after the request |
| `cancel_requested` | True once `cancel()` was called |
| `await wait(timeout=None)` / `result(timeout=None)` | the `RunResult` once the run ended |
| `async for ev in events()` | every event from the first, live, ending after the terminal event; iterating again replays the stream |
| `snapshot()` | the events so far, in order |
| `record_path` / `summary_path` | `<runs_dir>/<id>.jsonl` (the record) and `<runs_dir>/<id>.json` (the summary) |
| `exception` | the exception that failed the run, if any |

`RunResult` carries `run_id`, `status`, `decision` (`accepted` or `escalate`), `artifacts`,
`record_path`, `summary_path`, `reason`, `error` (`error_type`, `message`, `node`), and the
final `state` and summary `record`.

## Events

Every event is a frozen pydantic model with `run_id`, `seq` (starts at 1, no gaps),
`ts` (timezone-aware UTC), `type` and a typed `payload`. Unknown fields are refused.

| Type | When | Payload |
|---|---|---|
| `run.started` | first event of every run | `skill`, `provider` (`mock` when no key is configured), `model`, `models` per role, `adra_version`, `contract_version`, public `settings` (no secret), `intake` (text blob), `source` (connector and number, never a token), `skill_origin` (`built-in`, `entry point <module:attr>`, `register_skill <module>.<name>` or `playbook <pack>:<file>`), `rules` (the loaded packs and every rubric, prompt, standard, language, filter and playbook item with its origin) |
| `node.started` | a loop node begins | `node` (`intake`, `plan`, `ground`, `generate`, `critic`, `revise`, `finalize`), `round` |
| `node.finished` | the node ends, whatever happened | `node`, `round`, `outcome` (`ok`, `failed`, `cancelled`), `duration_ms`, `detail` |
| `tool.result` | each grounding tool returns | `name`, `tool`, `ran`, `reason`, `command` (argv list), `exit_code`, `duration_ms`, `timed_out`, `output` (text blob), `findings` (with `rubric_id`, `location` and `impact`), `data` |
| `model.call` | each chat-model call returns or raises | `node` (a loop node, or `playbook` for a playbook's generate call), `model`, `duration_ms`, `system`, `user`, `response` (text blobs), `usage` (tokens, when the provider reports it), `error` |
| `critic.verdict` | each critic pass | `round`, `clean`, `grounding_only`, `blocking` and `advisories` (each with `severity`, `rubric_id` and `impact`), `filtered` (each with the `finding`, `action` of `drop`, `downgrade` or `refused`, `reason`, `origin`, `original_severity`, `new_severity`), `attacks_tried`, `notes` |
| `revise` | each revision round | `round`, `mode` (`model`, `deterministic` or `custom`), `unresolved`, `draft` (text blob) |
| `run.decided` | terminal: the critic decided | `status` (`accepted` or `escalated`), `reason`, `rounds`, `critic_passes`, `duration_ms`, `artifacts` (text blobs) |
| `run.failed` | terminal: an exception stopped the run | `error_type`, `message`, `node`, `duration_ms` |
| `run.cancelled` | terminal: a cancel request was honored | `node`, `phase` (`queued` or `running`), `duration_ms` |

A **text blob** is `{text, length, sha256, truncated}`: the full text up to the run's limit
(`Settings.limits.max_text_chars`, 65 536 by default; `tool_output_chars`, 8 192 by default,
for command output), else a prefix with the full length and the SHA-256 of the full UTF-8
text.

Invariants: exactly one terminal event, always the last; `seq` strictly increasing with no
gaps; every `node.started` is closed by its `node.finished` before the next node starts.

The loop decides `accepted` when the critic finds no blocker. It decides `escalated` at
once when every blocker comes from deterministic grounding (or is the exact CI
reproduction check), since no revision of the draft can clear it, and otherwise after
`max_rounds` revision rounds. A configured provider rewrites the draft for its blockers
(`mode: model`); the offline mock, or an unusable model answer, keeps the deterministic
revision that records the unresolved blockers.

## Cancel

| When | Effect |
|---|---|
| before `start()` | the run ends at once with a single `run.cancelled` (`phase: queued`); `cancel()` returns `cancelled` |
| during a tool command | the command's whole process tree is killed (by its PID); the tool reports `tool.result` with `reason: cancelled` and its command; the run ends `cancelled`, not `failed`; `cancel()` returns `running` |
| during a model call | the call is not interrupted; the run ends `cancelled` as soon as it returns, before any further node |
| after the end | a no-op that returns the final status; the record is untouched |

## The record

`<runs_dir>/<run_id>.jsonl` is the record of truth, written while the run executes: each
event is validated, appended, flushed and synced to disk before any sink sees it, so a
crash keeps every event up to the crash. After the terminal event come optional
`record.note` lines (`sink_error` once per sink that raised, `sink_timeout` for sinks still
behind when the record was sealed) and one closing `record.seal` line with the event
count and the SHA-256 of every byte before it.

`<runs_dir>/<run_id>.json` is the summary written at the end: status, reason, start and
end times, `duration_ms`, per-node `steps` with durations, artifacts, token `usage` totals,
`sink_errors` counts, `error`, `events` and `record_sha256` (equal to the seal).

`RunStore(root)` reads them back: `list()` returns a `RunSummary` per record (`status`,
`events`, `sealed`, `verified`, `interrupted`), `open(run_id)` returns a `StoredRun` with
the same `id`, `status`, `record_path`, `cancel()`, `wait()`, `events()` and `snapshot()`.
A record without a terminal event belongs to a run still executing in this process (its
live status is reported) or to an interrupted run (`failed`, `interrupted: true`).

## Sinks

Sinks run on a separate thread, in event order. A slow sink never blocks the run: the end
of the run waits at most `Settings.limits.sink_drain_timeout_s` (10 s by default) before it
seals the record, and delivery continues in the background. A sink that raises keeps
receiving the next events; its first exception is noted once in the record and every
failure is counted in the summary. An `async def` sink is awaited on the sink thread's own
event loop.

## Settings per run

`Settings` is the whole configuration of one run; the handle takes a snapshot when it is
created, so a later change by the caller never reaches the run, and two concurrent runs
never see each other's values. Nothing inside a run reads or writes `os.environ`.

- `load_settings(environ=None, dotenv=".env", **overrides)` reads the environment and the
  `.env` file once, into a snapshot (explicit variables win), without writing the process
  environment.
- Provider keys are `SecretStr` values (`api_keys` per provider, `api_key` and `base_url` for
  a custom OpenAI-compatible endpoint); they never appear in a `repr`, an event or a record.
  `public_dict()` is what `run.started` records. A provider without a key runs on the
  offline mock, and `run.started` says `provider: mock`.
- `credentials` maps a connector to a credential source; `command_policy` is the command
  allowlist and timeout; `limits` holds the record and sink limits.

## Credentials

| Source | Resolves | Probe |
|---|---|---|
| `EnvCredentialSource(*names, environ=None)` | a token from the first set variable of a snapshot taken when the source is built | none |
| `AzureCliBearerSource(resource=AZURE_DEVOPS_RESOURCE)` | an Azure AD bearer (Azure DevOps by default; `LOG_ANALYTICS_RESOURCE` for Azure Monitor) | `az account get-access-token --resource <resource> --output json` |
| `GhCliTokenSource(hostname="github.com")` | the GitHub CLI token | `gh auth token --hostname <hostname>` |
| `DatabricksProfileSource(profile)` | a Databricks CLI profile name and host (the SDK resolves the secret) | `databricks auth profiles --output json` |
| `StaticCredentialSource(token)` / `NoCredentialSource()` | an explicit value / nothing | none |

Every probe is an argv list with a timeout and stdin closed, so a source never prompts. A
CLI that is not installed or not logged in makes `status()` report `missing` with the probe
that failed. `load_settings` builds one source per connector from the snapshot, or from
`ADRA_CREDENTIAL_<CONNECTOR>` (`env`, `gh-cli`, `az-cli`, `databricks-profile:<name>`, `none`).
`GitHubRepo`, `AzureDevOpsRepo`, `DatabricksData` (which also takes `profile=`) and
`AzureMonitorData` accept `credentials=`; a connector a run builds from a binding gets the
run's own source, or none.

## Health

`health()` returns a typed `Health` (`target`, `status` of `ok`, `unavailable` or `error`,
`reason`, `latency_ms`, `checked_at`) through a read-only probe: the emulator, GitHub
(`GET /repos/{owner}/{repo}`), Azure DevOps (`GET /{org}/_apis/projects/{project}`, no request
without a credential), Databricks (`current_user.me`), Azure Monitor (a token request), and
the model seam (`provider_health(settings)`, a `GET /models` with the run's key; `mock` is
always `ok`). `connector_health(binding, settings)` reports a binding, construction failures
included. A run whose connector is not `ok` ends `failed` with `ConnectorUnavailable` and
the reason, before any model call.

## Commands

Every external command runs through `adra.tools.commands.run_command`: an argv list (a
string is split without a shell, so `&&`, `|`, `;` or `$(...)` are literal arguments), a
program from the allowlist (`CommandPolicy.allowed`; by default git, the Databricks CLI,
Python, pytest and coverage) resolved on the policy's own search path, stdin closed, a
timeout, and the whole process tree killed on timeout or cancel. On Windows, a `.cmd` or
`.bat` program is refused when an argument carries a `cmd.exe` metacharacter.

## End to end, offline

The emulator and the mock provider need no key and no network:

```python
import asyncio

from adra import PullRequestSource, RunStore, Settings, start_run


async def main() -> None:
    settings = Settings(runs_dir="runs")          # provider "mock": offline
    handle = await start_run(
        "code_review", settings=settings,
        source=PullRequestSource(number=101, binding={"provider": "emulator"}))
    async for event in handle.events():
        print(f"{event.seq:>3} {event.type}")
    result = await handle.wait()
    print(result.status, result.reason)
    print(result.record_path.name, list(result.artifacts))

    stored = RunStore("runs").open(handle.id)    # re-open from the record
    print(stored.summary.sealed, stored.summary.verified)


asyncio.run(main())
```

It prints 21 events (`run.started`; the `intake` node that reads the pull request, `plan`,
`ground` with four `tool.result` (language scan of the added lines, test discovery, deletion
scan, the exact CI command), `generate` and `critic` with their `model.call` and the
`critic.verdict`, `finalize`; then `run.decided`) and ends `escalated`: the emulator pull request 101 carries an AI-authorship
leak, a test file CI never collects and a CI run with zero tests, all settled by
deterministic tools, so the run escalates after one critic pass.

The same run from a terminal, printing each event as a JSON line:

```bash
python -m adra run code_review --emulator-pr 101 --events --runs-dir runs
python -m adra runs list --runs-dir runs
python -m adra runs show <run_id> --runs-dir runs
python -m adra runs compare <run_a> <run_b> --runs-dir runs   # judge, outside the loop
python -m adra run code_review --emulator-pr 101 --pack <pack_dir> --runs-dir runs
python -m adra models                                         # model catalog, offline
```

`--pack` (repeatable) adds a rules pack and `--playbooks` (repeatable) a folder of playbook
files; both are read once into the run's settings.

Exit codes: 0 accepted, 2 escalated, 1 failed, 130 cancelled (Ctrl+C cancels the run).

## The contract

`docs/contracts/adra-run.schema.json` is the JSON Schema (draft 2020-12) of the contract:
the root validates one event, `$defs/RecordLine` one record line, `$defs/RunSummary` what a
store reports. `docs/contracts/examples/` holds one example per event type plus a note and
a seal line. Both are generated from `adra/events.py`:

```bash
python scripts/export_run_schema.py          # write
python scripts/export_run_schema.py --check  # exit 1 when a file is stale
```

The version follows semantic versioning: a new optional field or event type is a minor
version, a removed or changed field a major version.
