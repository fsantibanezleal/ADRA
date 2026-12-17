# 03 · The run record (provenance)

Every ADRA run leaves two files in the run store: the **record**, `<run_id>.jsonl`, written
event by event while the run executes and closed with a SHA-256 seal, and the **summary**,
`<run_id>.json`, written once when the run ends. The record is the evidence layer of
ADR-0006: every node, tool result, model call, critic verdict and the decision, in order,
each line validated against the `adra-run` contract (1.0.0, `docs/contracts/adra-run.schema.json`,
owner `adra/events.py`). The summary is the earlier `RunRecord` shape, kept for the
`document` skill and other consumers (`adra/provenance.py:10-12`).

Landing: [data-contract.md](./data-contract.md). The API that starts, follows and re-opens runs
is in [../run-api.md](../run-api.md).

## Where: the run store

```text
<runs_dir>/                 Settings.runs_dir: "runs" by default, ADRA_RUNS_DIR, or RunStore(root)
  <run_id>.jsonl            the record: run events, then record.note lines, then record.seal
  <run_id>.json             the summary: RunRecord.to_dict()
```

| Item | Value | Code |
|---|---|---|
| store directory | `Settings.runs_dir`, default `Path("runs")`; `load_settings` reads `ADRA_RUNS_DIR` once, before the run; `RunStore(root).start` sets it to `root` | `adra/config.py:126`, `adra/config.py:316-317`, `adra/run.py:860-861` |
| paths | `record_path = <runs_dir>/<run_id>.jsonl`, `summary_path = <runs_dir>/<run_id>.json` (directory resolved when the handle is created) | `adra/run.py:292-294` |
| run id | `YYYYmmdd-HHMMSS-<10 hex>` in UTC (sortable by start, unique), or a caller's id of letters, digits, `.`, `_`, `-` (no `..`, at most 128 characters) | `adra/provenance.py:44-46`, `adra/run.py:89`, `adra/run.py:284-285` |
| one record per id | a handle whose `<run_id>.jsonl` already exists raises `ValueError` before anything is written | `adra/run.py:295-296` |
| listing | `RunStore.list()` reads every `*.jsonl` in the directory, sorted by name (so by start time) | `adra/run.py:885-889` |
| re-opening | `RunStore.open(run_id)` returns a `StoredRun` over `<root>/<run_id>.jsonl`; an unsafe or unknown id raises `KeyError` | `adra/run.py:876-883` |

## When: as events happen

`RunHandle._emit` (`adra/run.py:441-456`) handles every event in this order:

1. assigns `seq = len(events) + 1` (starts at 1, no gaps);
2. builds and validates the event (`make_event`, `adra/events.py:351-359`) and serializes it;
3. re-parses the JSON line (`parse_event`), so the live copy equals the copy read back from disk;
4. appends the line to the record (`RecordWriter.append`);
5. adds it to the in-memory list and wakes `events()` and `wait()` consumers;
6. queues it for the sinks, which run on their own thread.

The disk write comes before any sink or consumer sees the event, and an event after the
terminal one is refused (`adra/run.py:443-444`).

`RecordWriter` (`adra/provenance.py:73-118`) writes the file:

- it creates the file on the first line with mode `"xb"` (exclusive create: an existing file
  is never overwritten) (`adra/provenance.py:88-91`);
- each line is UTF-8 JSON plus `\n`, followed by `flush()` and `os.fsync()`, so a crash keeps
  every line written before it (`adra/provenance.py:92-94`, `adra/provenance.py:96-104`);
- it keeps a running SHA-256 of every byte written (`adra/provenance.py:103`);
- once sealed, `append` writes nothing and returns `False` (`adra/provenance.py:99-101`).

## What: the record lines

Each line is one of three kinds (`RecordLine`, `adra/events.py:312-317`). Every model forbids
unknown fields and is frozen (`adra/events.py:64-65`); every `ts` is a timezone-aware UTC
timestamp (`adra/events.py:68-71`, `adra/events.py:214-217`).

| Line | Fields | Written by |
|---|---|---|
| run event | `run_id`, `seq` (from 1), `ts`, `type`, `payload` (typed per event type) | `RunHandle._emit`, `adra/run.py:441-456` |
| `record.note` | `type`, `ts`, `kind` (`sink_error` or `sink_timeout`), `sink`, `message`, `after_seq` | `RunHandle._finish`, `adra/run.py:648-658` |
| `record.seal` | `type`, `ts`, `events` (the event count), `sha256` (of every byte before the seal line) | `RecordWriter.seal`, `adra/provenance.py:106-118` |

Long texts (prompts, responses, drafts, artifacts, the intake, tool output) are **text blobs**
`{text, length, sha256, truncated}`: the full text up to the run's limit, else a prefix with the
full length and the SHA-256 of the full UTF-8 text (`TextBlob.of`, `adra/events.py:74-89`). The
limits are run settings: `Settings.limits.max_text_chars` and, for command output,
`tool_output_chars` (`adra/config.py:68`).

### How each event type lands in the record and the summary

| Event type | Emitted at | Payload highlights | In the summary `<run_id>.json` |
|---|---|---|---|
| `run.started` | first event, `adra/run.py:472` (payload `adra/run.py:505-516`) | `skill`, `provider` (`mock` when no key), `model`, `models` per role, `adra_version`, `contract_version`, public `settings` (no secret), `intake` blob, `source` (never a token) | its `ts` is `started_at` (`adra/run.py:473`, `adra/run.py:699-702`) |
| `node.started` | every node, `adra/runtime.py:90` | `node`, `round` | record only |
| `node.finished` | every node, whatever happened, `adra/runtime.py:103-106` | `node`, `round`, `outcome` (`ok`, `failed`, `cancelled`), `duration_ms`, `detail` | one `steps` entry each: `t`, `node`, `kind`, `round`, `outcome`, `duration_ms`, `payload` = `detail` (`adra/run.py:684-688`) |
| `tool.result` | each grounding tool, `adra/run.py:626-631`; on a cancel or an error, `adra/run.py:613-621` | `name`, `tool`, `ran`, `reason`, `command` (argv list), `exit_code`, `duration_ms`, `timed_out`, `output` blob, `findings` (with `rubric_id`), `data` | per-tool counts (`ran`, `findings`, `blocking`) in the `ground` step's payload (`adra/run.py:533-535`) |
| `model.call` | each chat-model call, returned or raised, `adra/llm.py:331-336` | `node`, `model`, `duration_ms`, `system`, `user`, `response` blobs, `usage`, `error` | `usage` totals, summed per token field (`adra/run.py:689-692`) |
| `critic.verdict` | each critic pass, `adra/run.py:546` | `round`, `clean`, `grounding_only`, `blocking` and `advisories` (each with `severity` and `rubric_id`), `attacks_tried`, `notes` | `clean`, blocking count, `grounding_only` and model in the `critic` step's payload (`adra/run.py:547-549`) |
| `revise` | each revision round, `adra/run.py:572-574` | `round`, `mode` (`model`, `deterministic`, `custom`), `unresolved`, `draft` blob | `mode` in the `revise` step's payload (`adra/run.py:575`) |
| `run.decided` | terminal, `adra/run.py:476-480` | `status` (`accepted` or `escalated`), `reason`, `rounds`, `critic_passes`, `duration_ms`, `artifacts` blobs | `status`, `reason`, `final_decision` (`accepted` or `escalate`), `artifacts`, and a closing `decide` step (`adra/run.py:694-698`) |
| `run.failed` | terminal, `adra/run.py:490-493` | `error_type`, `message`, `node`, `duration_ms` | `status` and `final_decision` `failed`, `error` (`adra/run.py:704-712`) |
| `run.cancelled` | terminal: queued, `adra/run.py:388-389`; running, `adra/run.py:483-485` | `node`, `phase` (`queued` or `running`), `duration_ms` | `status` and `final_decision` `cancelled` |

Exactly one terminal event closes every run, always the last event (`adra/run.py:462-500`).

## The sealed and verified record

When the run ends, `RunHandle._finish` (`adra/run.py:643-677`):

1. waits for the sinks up to `Settings.limits.sink_drain_timeout_s` (`adra/run.py:645`);
2. appends one `record.note` of kind `sink_error` per sink that raised (its first error and the
   `seq` it failed on) and one of kind `sink_timeout` per sink still behind
   (`adra/run.py:648-658`);
3. seals: the `record.seal` line carries the event count and the SHA-256 of every byte before
   it, and the file is closed (`adra/run.py:659`, `adra/provenance.py:106-118`);
4. writes the summary `<run_id>.json` (`adra/run.py:662-667`).

`read_record(path)` (`adra/provenance.py:132-163`) reads a record back. It returns the events,
the notes, the seal, and `verified`: the SHA-256 recomputed over the bytes before the seal line,
compared with the seal (`None` when there is no seal). A torn last line, from a crash during a
write, is skipped and reported as `partial_tail`.

`StoredRun.summary` (`adra/run.py:788-807`) reports a `RunSummary` (`adra/events.py:320-332`):
`run_id`, `skill`, `status`, `started_at`, `ended_at`, `events`, `sealed`, `verified`,
`interrupted`, `record_file`. The status comes from the terminal event (`adra/run.py:758-766`).
A record without one belongs to a run still executing in this process (its live status) or to
an interrupted run (`failed`, `interrupted: true`). `python -m adra runs list` prints the run
id, skill, status, event count, `sealed` and `verified` of each record (`adra/__main__.py:114-116`).

## The summary file (`RunRecord`)

`RunRecord` (`adra/provenance.py:166-191`) is built from the events by `RunHandle._summary`
(`adra/run.py:679-712`) and written by `RunRecord.write` as indented JSON with
`ensure_ascii=True` (`adra/provenance.py:223-228`). `to_dict()` (`adra/provenance.py:198-221`)
gives these keys, in order:

| Key | Meaning |
|---|---|
| `run_id`, `skill` | the run |
| `status`, `reason` | `accepted`, `escalated`, `failed` or `cancelled`, and the decision reason |
| `started_at`, `ended_at`, `duration_ms` | the `run.started` and last event timestamps (ISO 8601, UTC) and the run duration |
| `provider`, `model` | the provider that ran (`mock` when no key) and the configured model |
| `adra_version`, `contract_version` | the engine version and `adra-run` contract version |
| `intake` | the intake the run used (from the pull request when the run had a source) |
| `steps` | one entry per `node.finished`, then `decide` when the critic decided |
| `final_decision` | `accepted` or `escalate` when the critic decided, else the status |
| `artifacts` | file name to markdown |
| `usage` | token totals from `model.call` events |
| `sink_errors` | failures per sink |
| `error` | `{error_type, message, node}` of a failed run, else `null` |
| `events`, `record_file`, `record_sha256` | the event count, the record's file name, and the seal hash (`null` if the seal could not be written) |

`RunRecord.event(node, kind, payload)` (`adra/provenance.py:193-196`) remains for callers that
build a record by hand; the run handle derives `steps` from the events instead.
`RunRecord.summary()` (`adra/provenance.py:230-238`) gives the one-line view
(`run <id> | skill=... | decision=... | critic_passes=N | last_clean=...`).

## The typed domain model behind the events (`adra/state.py`)

| Type | Key fields | Becomes |
|---|---|---|
| `Severity` | `BLOCKER > MAJOR > MINOR > NIT`; `.is_blocking` (blocker, major) | `severity` in every finding |
| `Finding` | `severity, category, message, location, evidence, suggested_fix, source, rubric_id` | `FindingRecord` in `tool.result` and `critic.verdict` (`adra/run.py:257-258`, `adra/events.py:92-102`) |
| `ToolResult` | `tool, ran, findings, data, reason, command, exit_code, duration_ms, timed_out, output` | `tool.result` (`adra/run.py:608-632`) |
| `CriticVerdict` | `clean, blocking, attacks_tried, notes, advisories, grounding_only` | `critic.verdict` (`adra/run.py:634-640`) |
| `RunState` | `skill, intake, plan, grounding, draft, findings, critic_history, rounds, decision, artifacts` | the mutable state of one run; `RunResult.state` |

## Why immutable, and why it matters

Append-only provenance is the audit trail (internal algorithmic auditing, model-card practice,
W3C PROV; see [../../refs/README.md](../../refs/README.md) §6). The record is written as the run
happens, never rewritten, and sealed with a hash anyone can recompute, so a verdict and the tool
evidence behind it are on disk, not in the model's prose. The `document` skill turns the summary
into PR, experiment and methodology pages (see [../use-cases/05_document.md](../use-cases/05_document.md)).

![One run record, five layers of history](../images/history_layers.svg)

## What this IS and is NOT

- **IS** an append-only, per-run evidence record (`.jsonl`) with a verifiable seal, plus a
  summary (`.json`) written once at the end.
- **IS NOT** a log you edit: the record file is created exclusively, only appended to, and
  closed by its seal; a changed byte fails verification.

## See also

- [../run-api.md](../run-api.md): starting, following, cancelling and re-opening runs.
- [../architecture/03_data-flow.md](../architecture/03_data-flow.md): the contracts that flow into
  the record.
- [../use-cases/05_document.md](../use-cases/05_document.md): rendering the record to docs.
- [../adr/ADR-0006-immutable-provenance.md](../adr/ADR-0006-immutable-provenance.md)
