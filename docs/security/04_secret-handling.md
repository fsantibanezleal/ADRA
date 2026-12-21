# 04 · Secret handling (BYOK, two-repo split)

ADRA is **public-destined OSS** and holds **no secrets, ever**: only `.env.example`. Real
providers and connectors work with the user's **own tokens supplied locally** (BYOK), read from the
environment and never stored or logged by ADRA (ADR-0009).

Landing: [security.md](./security.md).

## BYOK · bring your own key

- Provider keys (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, …) and connector tokens (`GITHUB_TOKEN`,
  `AZURE_DEVOPS_PAT`, `DATABRICKS_TOKEN`, …) are read from the **environment** (or `.env`, which is
  gitignored).
- They are **never persisted** by ADRA: nothing writes a key to disk, the run record
  (`provenance.py`) logs `provider` + `model` but no credential, and the connectors set the auth
  header without logging the token.
- The `.env` loader (`config.read_dotenv`) reads the file into a snapshot without touching the
  process environment; `load_settings` lays the environment over it, so explicit env vars always
  win, and a committed `.env` is never relied upon (and never committed; only `.env.example`
  ships).
- Keys are `SecretStr` values in the per-run `Settings`: a run takes a snapshot when it is created
  and never reads `os.environ`, so two concurrent runs never see each other's keys, and keys
  never appear in a `repr`, an event or the record (`run.started` records `public_dict()` only).

## The secret patterns, public (issue 54)

A rules pack or a playbook that holds a credential-shaped value is refused
(`adra/rules_pack.py`). The patterns are public as `adra.rules_pack.secret_patterns()`: an
immutable tuple of `(label, compiled pattern)` pairs (private key, provider API key,
source-control token, chat token, cloud access key, workspace token, credential assignment),
so an application that embeds ADRA refuses a secret in its own configuration, a data binding
for example, with the same patterns. The private name `_SECRETS` is a deprecated alias of the
same tuple, removed in 0.10.0.

## English-only + AI-authorship-leak scan

Anything ADRA would write to disk (a PR body, a doc, a commit-message-shaped artifact) is scanned
by `lang_tools.scan_language` before it lands:

- **AI-session leak** (`co-authored-by`, `claude`, `anthropic`, "generated with … (claude|ai)",
  "as an ai") → **BLOCKER** (rubric `language_leak`).
- **Spanish content** (function-word + accent markers) → MAJOR.

This is both a quality rule and a leakage control: a prompt-injected or accidental attempt to
insert AI attribution into committed text is blocked at the boundary.

## The two-repo split (ADR-0009)

| Repo | What it holds | Secrets |
|---|---|---|
| **`ADRA` (this repo)** · public-destined OSS | engine + connectors + emulator + CLI + docs | **none, ever**: only `.env.example`; runs offline with the emulator; real connectors use the user's own local tokens |
| **`ADRA_Console`** · private | a private web app + backend that *consumes* `adra` | holds keys from the operator's private secret store; runs experiments + real connections behind access control |

The open repo is safe to publish; the owner's keys live only on the access-gated console, never in
the repo or a public demo. (Operational rule: secrets live only in the operator's secret manager; no
app repo commits a real `.env`.)

## Defence-in-depth on data writes

- Every data connector is read-only: the read guard rejects DDL, DML and control statements
  in-loop, whatever `allow_external` says, and the connector should be backed by a SELECT-only
  grant at the RBAC level
  (see [01_read-only-default.md](./01_read-only-default.md) and
  [../frameworks/03_databricks-sdk/01_usage-and-safety.md](../frameworks/03_databricks-sdk/01_usage-and-safety.md)).
  With `allow_external` false a data connector looks up no credential at all.
- Secrets are never written to the run record or logged (provenance logs only provider+model;
  connectors set the auth header without logging the token). A dual-LLM split, the agent that
  reads untrusted content holding no write capability, is planned for the connector phase, not yet
  implemented (see [03_untrusted-content.md](./03_untrusted-content.md)).

## What this IS and is NOT

- **IS** a zero-secret public engine, BYOK from the environment, with disk-bound text scanned for
  leaks.
- **IS NOT** a place secrets are stored or logged. The connected, key-holding instance is the
  separate private console.

## See also

- [../adr/ADR-0009-two-repo-split-and-secrets.md](../adr/ADR-0009-two-repo-split-and-secrets.md)
- [../guides/05_local-scripts.md](../guides/05_local-scripts.md) · the `.env` workflow.
- [../frameworks/01_pydantic-ai/03_usage-and-gotchas.md](../frameworks/01_pydantic-ai/03_usage-and-gotchas.md)
  · BYOK provider keys.
