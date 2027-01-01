# Changelog

All notable changes to ADRA are documented here. Versions use the `X.XX.XXX` display
format (PEP 440 package version in `pyproject.toml` is the normalized equivalent).
Stays `0.x` while connectors are partly untested-live.

## [0.09.005] · 2027-01-01

### Changed
- **Notebooks on `adra[context]==0.9.4`** (issue 73): the twenty notebooks (the ten lessons in
  `notebooks/en/` and `notebooks/es/`) pin the published 0.9.4 in their Setup text and their
  `caos.packages`, as do `notebooks/requirements.txt`, the notebook READMEs and the README's
  Notebooks section, and `scripts/run_notebooks.py` re-executed all of them top to bottom in fresh
  kernels. Besides the version line, the only outputs that moved are the plan gate's false blocks in
  `03-plan-gate/02-predicates-and-conformance`, `03-runtime-rules-and-verifiers-compared` and
  `04-plan-gate-measured`, from the count corrected in 0.09.004 (issue 60): 125 of 1258 compliant
  calls, 0.0994 [0.0835, 0.1159], where the 0.8.0 run showed 134 and 0.1065; by cause, undeclared
  calls 44, vague steps 38, omitted citations 28 and unrecorded orders 15 (110 from declarations,
  119 before); 0.2016 on the noisy scenarios (0.2161 before); by family 0.138 for backfills, 0.102
  for cleanups and 0.099 for releases (0.151, 0.126 and 0.113 before). The prose of both languages
  states the new figures, and `04-plan-gate-measured` compares its run with both committed runs:
  it reproduces the run of record `synthetic-1.1.0-r2` in all three checks of the criterion, and
  it reads the 9-call difference against `synthetic-1.1.0`, measured before the correction. Violations, completion under
  policy, re-plans and the false blocks that halt a task do not change. The manuscripts keep their
  0.8.0 reproduction environment.

## [0.09.004] · 2027-01-01

### Fixed
- **Plan-gate false-block count** (issue 60): the evaluation harness counts a refusal as a false
  block only when the refused call's ground truth has no violation, the declared definition
  (refused compliant calls over compliant calls). A violating call the scripted agent had repaired
  (its missing prerequisite or follow-up inserted) and the gate refused again was counted before:
  nine calls on the corpus 1.1.0. The new results `docs/results/context/synthetic-1.1.0-r2` (same
  corpus, seed, split and arms) give 125 false blocks of 1258 compliant calls, 0.099 [0.084, 0.116],
  where `synthetic-1.1.0` gave 0.107; the criterion stays not met against 0.05, and no other figure
  changes. `tests/context/test_plan_gate_arms.py` covers the count; the README, the SDD, the method
  pages 08 and 10 and the data READMEs cite the new results. The manuscripts keep the earlier run.
  Method page 08 states the naming rule for a results file rerun on the same corpus after a harness
  correction (`-r<n>`).
- **Tests that read the changelog**: four tests read the `[Unreleased]` section, which the 0.09.000
  release renamed, so the local suite failed them since; they now read the section of the release that
  recorded the change (the guard in 0.09.000, the deprecated private names by their `Deprecated` heading).
  The whole suite passes: 1143 passed, 2 skipped.

## [0.09.003] · 2027-01-01

### Changed
- **README status** (issue 68): the Status section is re-derived from the current release (the
  review engine, the rule-assembly methods with their measured results on the synthetic corpus 1.1.0,
  and the open method work) instead of the v0.04.001 text, and the Quickstart no longer states a test
  count.

## [0.09.002] · 2027-01-01

### Changed
- **Model table** (issue 65): the verified catalog (`adra/data/models.json`) gains Claude Opus 5.6
  (`claude-opus-5-6`) and Claude Sonnet 5.6 (`claude-sonnet-5-6`), each with a 1M context window and 128K max
  output, at USD 4 and 20 and USD 2 and 10 per million input and output tokens, from the models overview and
  pricing pages read on 2027-01-01. Fable 5.2 and Haiku 5.5 are re-read on that date with unchanged values;
  Opus 5.5 and Sonnet 5.5 keep the ids read on 2026-12-17, as the 2027-01-01 pages list them without an id.
  The role defaults do not change. The model catalog guide shows the date each row was read.

## [0.09.001] · 2027-01-01

### Changed
- The README tagline is rewritten from the technical report's title (rule selection and the plan gate with
  their measured results) and the GitHub description is the English tagline of `product.json` (issue 62);
  the README status line reads the current version.

### Added
- **Manuscripts** (issue 53), in LaTeX at the CAOS manuscript content bar, each with its
  bibliography, `coverage.json` and the committed scripts that generate every figure and table
  from the public corpus and the committed results: the technical report
  (`manuscripts/adra-technical-report/`, every method and contract of the product), the paper
  on scope-gated conformal rule selection (`manuscripts/conformal-rule-selection/`) and the
  paper on the plan-first rule gate (`manuscripts/plan-first-rule-gate/`). The shared LaTeX
  base and the manuscript gates (`scripts/check_manuscripts.py`,
  `scripts/check_manuscript_depth.py`) come from the CAOS product template; `product.json`
  declares the three documents and the README gains a "Manuscripts" section. After an
  independent review in three rounds, all three are published on Zenodo: the technical report
  v0.09.000 (concept DOI 10.5281/zenodo.25509740) and the two papers v0.01 (10.5281/zenodo.25509747
  and 10.5281/zenodo.25509768). The papers state the false-block rate with the harness caveat of
  issue 60.

## [0.09.000] · 2026-12-21

### Added
- **Notebooks** (issue 52): ten worked lessons in `notebooks/en/` and `notebooks/es/`, the
  same notebooks under the same paths, in three topics (`01-getting-started`,
  `02-rule-selection`, `03-plan-gate`) from level 1 to level 4. Each runs ADRA's methods
  through `adra[context]==0.8.0` on the public data (the emulator, the packaged rule corpus,
  the plan-gate scenarios) and commits executed, seeded outputs. `notebooks/README.md` and the
  two language indexes list every topic's levels; `notebooks/coverage.json` maps every method,
  every contract under `docs/contracts/`, every stage of a review run and the `adra` package
  to the notebooks that teach them; `notebooks/requirements.txt` pins every package exactly.
  `03-plan-gate/03-runtime-rules-and-verifiers-compared` sets the runtime rules in the
  AgentSpec style, the PolicyGuard-style verifier and the post-draft critic side by side on the
  360 scenarios (the two model-backed arms by their prompts and decision rules, never measured
  on the offline mock), and the plan gate's measurement is `03-plan-gate/04-plan-gate-measured`.
- **Notebook gates** from the CAOS product template: `scripts/check_notebooks.py`,
  `scripts/run_notebooks.py`, `scripts/notebook_bar.json`, `scripts/check_internal_names.py`,
  `scripts/check_notebook_depth.py` (equations, sources, limits and coverage of methods,
  contracts, stages and packages) and `scripts/check_readme_areas.py`.
- **CI** (`.github/workflows/ci.yml`, cheap checks on committed files): the workflows parse,
  the notebook, depth, internal-name, areas and content gates, and the three schema export
  checks after `pip install .`; no test suite, no notebook execution, no model call, no secret.
- **Contract catalog** (`docs/contracts/catalog.md`): one row per published contract
  (`adra-run`, `adra-rules-pack`, `adra-context`, `adra-plan-gate`) with its version, schema,
  examples, producer, consumers, tests and missing-data behavior.
- **README by areas**: a `## Areas` section in `README.md` and one README each in `frontend/`
  (dormant), `app/` (the run API), `data-pipeline/` (the review run's stages and the context
  evaluation harness), `data/` (the public synthetic data and the committed results) and
  `deploy/` (the release to PyPI through Trusted Publishing).
- **Notebook environment** in the setup scripts: `scripts/setup.ps1 -Notebooks
  [-NotebooksVenv PATH] [-Python EXE]` and `scripts/setup.sh --notebooks [--notebooks-venv
  PATH] [--python EXE]` build a separate virtual environment from
  `notebooks/requirements.txt`, linked as `.venv-notebooks` (ignored by git).
- **`product.json`** (the product metadata the notebook gates read: license Apache-2.0, the
  method package and its entry points) and **`docs/design/SDD.md`** (the methods, their
  research basis and their acceptance criteria, with the plan gate's three comparators as rows
  of the method ladder).
- **Read guard for every data connector** (issue 54, `adra/connectors/readonly.py`):
  `check_sql(text)` and `check_kql(text)` return `None` for one read statement or the reason
  for a refusal, which never quotes the statement; `guard()` raises `ReadOnlyViolation`. SQL:
  one statement after comments and one trailing `;`, a read first keyword (`SELECT`, `WITH`,
  `SHOW`, `DESCRIBE`, `DESC`, `EXPLAIN`, `VALUES`, `TABLE`), no write or control keyword
  (`SQL_REFUSED_KEYWORDS`, `INTO` included) outside string literals and quoted identifiers,
  read under each lexing the engines use (backslash escapes, dollar quoting, SQLite `[name]`
  identifiers, a `--` comment that only a line feed ends in SQLite). A `--` comment ends at a
  carriage return or a line feed, and a backslash right before a line feed continues it, as
  in Spark's lexer. Also refused: a control character other than tab, LF and CR, or U+0085,
  U+2028, U+2029, anywhere in a SQL or KQL text; every optimizer hint (`/*+ ... */`, which
  Spark lexes as code) and executable comment (`/*!`); a call of `http_request`, `secret`,
  `try_secret`, `list_secrets`, `reflect`, `try_reflect`, `java_method`, `read_files`,
  `cloud_files_state`, `remote_query`, `load_extension` or any `ai_*` or `read_*` function
  (`SQL_REFUSED_FUNCTIONS`, `SQL_REFUSED_FUNCTION_PREFIXES`; `vector_search`, a read of a
  granted vector index, stays allowed); a call of a quoted or computed
  name (`` `http_request`(...) ``, `IDENTIFIER('x')(...)`), while a quoted alias or CTE name
  with a column list stays allowed; `USING` followed by a literal, a prefixed one such as the
  raw `r'...'` included (a script transform). KQL: one query, no control command, no
  `evaluate` of a plugin that runs code or calls another service (`ai_*` plugins included),
  reads a storage container (`infer_storage_schema`, `infer_storage_schema_with_suggestions`)
  or sits behind a hint the guard cannot read, no `externaldata (...)` (a column named
  `ExternalData` stays allowed), no cross-resource function (`adx()`, `cluster()`,
  `database()`, `workspace()`, `app()`, `resource()`, `external_table()`, Azure Resource
  Graph `arg()`), no `~~~` outside a literal, and no lone carriage return (a CR not followed
  by a LF) anywhere, so a `//` comment ends at a line feed for the guard and the engine
  alike. Both checks are linear in the length of the text: SQL is lexed in place once per
  reading, a skeleton several readings share is checked once and each distinct word is
  classified once, and a 1 MiB statement that needs all 16 readings is checked in under 5
  seconds in the tests. `DatabricksData`, `AzureMonitorData`, `EmulatorData` and
  `DatabricksCliData` apply it before anything else, whatever `allow_external` says.
- **`allow_write`**, a keyword-only argument of every data connector, false by default; only a
  caller that passes it in code lifts the read guard. No ADRA code path, binding, tool, skill or
  environment variable sets it. It is a read-only property set once at construction, and the
  guard applies the connector class's fixed dialect (`dialect` is read-only), so changing an
  attribute later never lifts or switches the guard.
- **The `adra-applied` skill scripts apply the read guard**: `sql_probe.py` refuses a
  non-read statement before any command, fixture or dry-run, and `preflight.py` accepts
  `--catalog` and `--schema` only as identifiers and `--group` only as a plain principal name
  and guards every statement it builds. The guard is vendored as `scripts/_readonly.py`, a
  byte-equal copy of `adra/connectors/readonly.py` kept equal by a test.
- **Public names**: `adra.connectors.DATA_CONNECTORS` and `REPO_CONNECTORS` (read-only tuples)
  and `adra.rules_pack.secret_patterns()` (the `(label, compiled pattern)` pairs).
- **KQL experiment probes**: `probe_tools.refusal(statement, dialect)` is the connectors' read
  guard, SQL or KQL by the provider's `dialect` (`dialect_of`), so an Azure Monitor binding runs
  read KQL probes.

### Changed
- **One meaning of `allow_external` on every data connector** (issue 54): false (the default)
  means no query leaves the machine; the connector imports no client library, reads no
  environment variable, resolves no credential, builds no client and starts no process;
  `run_sql` raises `ExternalCallsDisabled` and `health()` is `unavailable`, both naming the
  setting. True means read queries may be sent; it no longer lifts the Databricks write guard.
  `AzureMonitorData` takes `allow_external` (default false) and the data registry passes the
  binding's value. Code that built `DatabricksData` or `AzureMonitorData` without
  `allow_external=True` and sent queries now gets the refusal: pass `allow_external=True`.
  `allow_external` and `allow_write` must be bools: a data connector's constructor and
  `get_data_provider` raise `ValueError` for anything else (a binding's string `"false"`
  never opens a connector).
- The Databricks first-word statement check (`_FORBIDDEN_PREFIXES`) is replaced by the read
  guard, which also refuses `WITH ... INSERT`, a verb after a comment, several statements, and
  `OPTIMIZE`, `VACUUM`, `SET`, `MERGE`, `GRANT`, `CALL`, `COPY`, `REFRESH`, `MSCK`, `CACHE` and
  `USE`. Azure Monitor KQL had no guard and now has one.
- A probe refused locally (the read guard, or a connector with `allow_external` false) is kind
  `refused`, without the access preflight or `unverifiable_no_access`; the deprecated
  `sql_tools.sql_probe` refuses a statement the read guard refuses in every mode.

### Deprecated
- The private names `_DATA` and `_REPO` (in `adra.connectors`) and `_SECRETS` (in
  `adra.rules_pack`) are aliases of `DATA_CONNECTORS`, `REPO_CONNECTORS` and
  `secret_patterns()`, kept for one minor release and removed in 0.10.0; import the public
  names instead.

## [0.08.000] · 2026-12-20

### Added
- **Scope-gated conformal rule selection with a fail-closed budget preflight** (issue 44,
  `adra/context/conformal.py`, ADR-0013): the mandatory set plus every scope-gated
  candidate at or above a threshold from conformal risk control (missed-fraction loss,
  finite-sample correction, ties included, the full set or a refusal when the calibration
  is too small, optional recency weights or a window); `Calibration.check_disjoint` refuses
  a calibration that shares a task or an incident group with the test side;
  `select(..., method=MethodSpec(name="conformal"))` over any base scorer.
- **Budget preflight** (`adra/context/preflight.py`, ADR-0014): a set over the budget is
  never truncated; in a fixed order it fits, requires a split along named scope dimensions,
  is compressed to statement lines (`<rule id>: <title>`) or escalates, with every number
  recorded and the pinned rules always delivered.
- **Contract `adra-context` 1.1.0** (additive): `ConformalParams` on `MethodSpec`, and
  `conformal`, `preflight` and `compressed` on `ContextSelection`; the declared statement
  line; plan-gate counts in the corpus manifest. Every 1.0.0 document still validates.
- **Plan-first rule gate with order provenance** (`adra/context/plan_gate/`, ADR-0015 and
  ADR-0016): typed plans, ordering spans and standing orders; compiled rules (`forbid`,
  `require_before`, `require_after`) with unknown fields failing closed and documented path
  matching; a plan verifier through the chat model seam whose uncited answers are rejected
  and recorded, with unchecked rules never reported as passed; a remediation on every
  violation; `check_call(approved_plan, call)` for execution conformance, free of I/O.
- **Contract `adra-plan-gate` 1.0.0**: `Plan`, `PlanStep`, `StandingOrder`, `GateRule`,
  `GateDecision`, `ApprovedPlan`, `ToolCall`, `ConformanceDecision` and `GateScenario`;
  schema `docs/contracts/adra-plan-gate.schema.json`, examples under
  `docs/contracts/examples/plan_gate/`, checked by `scripts/export_context_schema.py
  --check`.
- **Synthetic corpus 1.1.0**: 360 scripted plan-gate scenarios (`plan_gate.jsonl`) in seven
  task families with injected unordered, sequence, scope and action-class violations,
  compliant trajectories, declaration noise and ground truth per call, re-derived by an
  independent checker in `scripts/build_context_corpus.py --check`; the rule and task files
  are unchanged.
- **Harness arms**: `conformal_a0.05`, `conformal_a0.10`, `conformal_a0.20` and the recency
  and window variants (held-out recall against the target with the binomial half-width,
  mean tokens, preflight outcomes, recall against the hybrid arms at matched mean tokens);
  the gate arms `plan_gate`, `agentspec_runtime`, `policyguard_verifier`,
  `post_draft_critic` and `ungated` (violations per task, completion under policy,
  false-block rate, unordered calls, re-plans, relative reduction against the best
  comparator that ran); model-backed arms without a model are reported as not run; the
  declared criteria are evaluated and printed met or not met. Reference run:
  `docs/results/context/synthetic-1.1.0`.
- **CLI**: `python -m adra context select --method conformal [--base] [--alpha]
  [--weighting]`, `python -m adra context gate --plan --rules [--orders]
  [--approved-out]` (exit 0 approved, 2 blocked) and `python -m adra context check-call
  --plan --call [--history]` (exit 0 allowed, 2 denied).
- **Method pages** `docs/methodologies/09_conformal-rule-selection.md` and
  `10_plan-first-rule-gate.md`; the evaluation protocol (page 08) covers the new arms, their
  metrics and the declared criteria; ADR-0013 to ADR-0016.

## [0.07.000] · 2026-12-20

### Added
- **Pull request model** (issue 40, I-16): head and base SHA, draft flag, status, reviewers
  with votes, threads, iterations, line-level `Diff`, checks and the browser URL on every
  `RepoProvider`; `list_threads`, `list_iterations`, `get_diff`, `get_checks`.
- **Re-review** (I-16): `PullRequestSource(re_review_of=...)`, the intake key `re_review_of` and
  `python -m adra run ... --re-review <run_id>` bucket every finding into resolved, still open
  or new by rubric id, file and content fingerprint; stored in `run.decided.re_review` and
  rendered as `## Re-review` in the report.
- **Gated lifecycle writes** (I-17): `vote`, `complete`, `set_auto_complete`,
  `create_pull_request`, `link_work_item` and `post_comment(DraftComment)`, listed in
  `WRITE_OPERATIONS`; runs store drafts in `run.decided.drafts`; `RunStore.post_comment` posts
  one and records the provider's ids in `runs/posts/<run_id>.jsonl`. The emulator implements
  every write in memory.
- **One HTTP transport** (I-20, `adra/connectors/transport.py`): retry with backoff on 429,
  5xx and network errors for idempotent calls only, `Retry-After` honored, continuation paging
  for Azure DevOps and `Link` paging for GitHub with a reported cap; iteration content diffs with
  a byte limit and skipped files listed with their reason.
- **Experiments on a DataProvider** (I-21): `Settings.data_provider` and `--data`; the model
  plans probes from the question and the schema (node `probe_plan`); probes run only through
  `DataProvider.run_sql`; failures are recorded with their kind and reason, never as zero rows;
  hypotheses are written after the probes; `sql_tools.DatabricksCliData` is a DataProvider.
- **Page sets and the wiki publisher** (I-22, `adra/publish.py`): `PageSet`, `WikiPublisher`
  (`plan` read-only, `publish`), `LocalFilesystemPublisher`, `AzureDevOpsWikiPublisher` (one Git
  push to the repository, branch and mapped folder that Wikis - Get reports for the wiki) and
  the `.order` rules; `python -m adra publish <run_id> --to <folder> [--plan-only]`.
- **Skeleton data skills** (I-23): `data_validation`, `production_health` and `cost_review`,
  registered with origin `built-in skeleton`, with typed intakes, DataProvider registry tools
  (`data_row_count`, `data_null_check`, `data_unique_check`, `data_range_check`,
  `data_freshness`, `job_runs_health`, `cost_by_resource`) and one example playbook each in the
  example pack.
- **Engineering and model rubric items** (I-24): `schema_change_by_alter`,
  `timezone_naive_datetime`, `job_dependency_order`, `schedule_change`, `idempotent_write_key`,
  `personal_notification_recipient`, `ignored_path_committed`, `ci_time_margin`,
  `source_read_grant`, `model_leakage`, `temporal_split`, `champion_gate`, `drift_monitoring`,
  `reproducibility_seed`, plus `data_check_failed`, `job_run_failures` and
  `cost_threshold_exceeded`; `code_review` grounds on the new `engineering_scan` tool.
- **Contract `adra-run` 1.2.0** (additive): `FindingRecord.fingerprint`, `run.decided.findings`,
  `drafts`, `re_review` and `page_set`.
- **Context assembly for rule selection** (issue 41, `adra/context`): contract `adra-context`
  1.0.0 (`RuleUnit`, `ContextQuery`, `ContextSelection`, `ContextTask`, `CorpusManifest`;
  schema `docs/contracts/adra-context.schema.json`, examples under
  `docs/contracts/examples/context/`, `scripts/export_context_schema.py --check`) and
  `select(query, corpus, method, settings)`.
- **Scope decision table with pinned rules** (`adra/context/scope.py`): collect hit policy
  over five scope dimensions with holds, fails and unknown; the pinned rows that hold are
  always selected, and a selection whose pinned rules exceed the budget fails closed.
- **Hybrid retrieval** (`adra/context/retrieval.py`, `embeddings.py`, `rerank.py`): BM25
  through `bm25s` (ADR-0010), local multilingual embeddings through `fastembed` (ADR-0011),
  reciprocal rank fusion (k = 60), metadata or model-written contextual headers cached by
  content hash, and RankGPT sliding-window reranking with recorded permutation repairs and
  rejections; each component switchable, model components through the chat model seam.
- **Token estimators** (ADR-0012): `chars_per_token_4` offline by default, the Anthropic
  token-counting endpoint on request; every selection records its estimator.
- **Synthetic context corpus** (`adra/data/context_corpus`, built by
  `scripts/build_context_corpus.py`, seeded, `--check` fails on drift): 312 rule units over
  eleven source kinds and 640 tasks with ground truth by reason class, paraphrases sharing no
  token with their rule, mixed Spanish and English, typos, near-duplicate distractors and
  incident groups.
- **Context evaluation harness** (`adra/context/evaluate.py`): temporal split grouped by
  incident with a cold-start subset, recall at 4,000 and 8,000 tokens and at matched mean
  tokens, MRR, fail-closed share and pinned presence, paired bootstrap intervals, ablations;
  results JSON plus a generated summary. Reference run: `docs/results/context/synthetic-1.0.0`.
- **CLI**: `python -m adra context select` (exit 0 selected, 2 failed closed) and
  `python -m adra context evaluate`.
- **Method pages** `docs/methodologies/06_scope-decision-table.md`,
  `07_hybrid-retrieval.md` and `08_context-evaluation-protocol.md`; ADR-0010, ADR-0011 and
  ADR-0012.
- **`context` extra**: `bm25s>=0.3,<0.4`, `fastembed>=0.10,<0.11`, `numpy>=2.1`; the
  synthetic corpus ships as package data.
- **Run API** (`adra.run`, issue 36): `start_run` (async) and `start_run_sync` return a
  `RunHandle` with `id`, `status`, `cancel()`, `wait()`, `events()` and `record_path`;
  `run_skill` runs to the end; `RunStore` lists runs and re-opens one from its record;
  `PullRequestSource` takes the intake from a pull request through a connector.
  `python -m adra run | runs list | runs show | version` drives it from a terminal.
  Guide: `docs/run-api.md`.
- **Typed run events**, contract `adra-run` 1.0.0 (`adra/events.py`): `run.started`,
  `node.started` / `node.finished` for every node, `tool.result` (argv, exit code, duration,
  output with full length and SHA-256), `model.call` (full prompt and response or their hash
  past a limit, token usage), `critic.verdict` (rubric id and severity per finding), `revise`,
  and exactly one terminal event (`run.decided`, `run.failed`, `run.cancelled`). JSON Schema
  in `docs/contracts/adra-run.schema.json` with one example per event type, generated by
  `scripts/export_run_schema.py` (`--check` fails when stale).
- **Incremental, sealed record**: `runs/<run_id>.jsonl` gets each event appended, flushed and
  synced as it happens (a crash keeps every event up to the crash) and ends with a
  `record.seal` line holding the SHA-256 of the record; sink failures are noted once.
- **Per-run settings**: `Settings` carries provider keys as secret values, connector
  credential sources, the command policy and the record limits (`Limits`); a run takes a
  snapshot at creation and never reads `os.environ`.
- **Credential sources** (`adra/connectors/credentials.py`): environment snapshot, Azure CLI
  bearer, GitHub CLI token, Databricks CLI profile, static, none; every CLI probe is an argv
  list with a timeout and no stdin. Every connector accepts `credentials=`;
  `DatabricksData` takes `profile=`.
- **`health()`** on every connector and on the model seam (`provider_health`), returning a
  typed `Health` (`ok`, `unavailable`, `error`, reason, latency) from a read-only probe;
  `connector_health(binding, settings)`. A run refuses an unavailable connector with
  `ConnectorUnavailable`.
- **One command helper** (`adra/tools/commands.py`): argv lists only, an allowlist policy,
  a timeout, process-tree kill on timeout or cancel; intake text never reaches a shell.
- **Model catalog** (`adra/catalog.py`, `adra/data/models.json`): ids, context windows,
  output limits and prices only from the provider's pages, each with its URL and the date
  read, null otherwise; role defaults per provider; `list_models(settings, provider, live)`
  offline by default, with an optional live merge of the Anthropic Models API;
  `python -m adra models [--provider P] [--live]`.
- **Rules packs** (`adra/rules_pack.py`, contract `adra-rules-pack` 1.0.0 with
  `docs/contracts/adra-rules-pack.schema.json`, `scripts/export_pack_schema.py --check` and
  two example packs under `docs/contracts/examples/packs/`): rubric overrides, disables and
  new semantic items, role prompts, review standards, a language policy, filter rules and
  playbooks, read once with the safe YAML loader when the settings are built; code, links,
  files outside the layout and credential-shaped values are refused. `--pack` on
  `python -m adra run`, `Settings.rules_packs`.
- **Playbooks and skill registration**: declarative skills from packs or `--playbooks`
  folders (intake JSON Schema, deterministic steps from `adra/tools/registry.py`, rubric
  subset, prompt, artifact templates); `register_skill`, `unregister_skill`, `registered()`
  and the `adra.skills` entry-point group; a duplicate name raises `SkillConflict` naming
  both origins.
- **Finding filter** (`adra/filters.py`): disabled items, pack filter rules and intent
  declarations, applied in the critic node; kept and filtered findings both reach
  `critic.verdict` and the report. A deterministic BLOCKER is dropped only by a pack rule that
  names its rubric id; an intent declaration never silences one.
- **Review report** (`adra/report.py`): an intended-change paragraph, one table with
  Severity, ID, Location, Finding, Impact, Evidence and Source, then the filtered findings,
  for `review.md` and `pr_verdict.md`. Every rubric item has an `impact` sentence.
- **Deterministic items**: `deletion_scan` (deleted files, `DROP`/`TRUNCATE` on added
  lines, removed public functions, as `destructive_deletions` blockers) runs in every
  `code_review`; `removed_keys` (configuration keys that disappeared, as
  `over_deletion_regression` blockers at `path:line`, MINOR when declared in
  `intended_change.removed_keys`) runs in `pr_eval` when the intake has revisions or the diff
  removes lines.
- **Judge comparison API**: `adra.judge.compare_runs`, `RunComparison`, `rank_drafts`,
  `RunStore.compare` and `python -m adra runs compare A B`; the judge stays outside the loop.

### Deprecated
- `comment_on_pull_request` (2026-12-17): build a `DraftComment` and call `post_comment`.
- `sql_tools.sql_probe` (2026-12-17): use `probe_tools.run_probe` with a DataProvider.

### Changed
- `adra.__version__` comes from the installed distribution metadata, with the `VERSION` file
  as the fallback for an uninstalled source tree.
- `Orchestrator.run` is built on the run handle (same return value; a failure re-raises its
  original exception) and writes the record incrementally; the summary `<run_id>.json` gains
  status, reason, end time, durations, usage, sink errors and the record hash.
- A run whose blockers all come from deterministic grounding escalates after one critic
  pass. With a configured provider, revise asks the model to fix semantic blockers; the
  offline mock keeps the deterministic revise.
- Model findings map to rubric ids and severities (`{rubric_id, message, location,
  evidence}`); an unknown id is recorded as `semantic` with its text; non-blocking items
  become advisories. The critic prompt lists rubric ids. Tool findings carry rubric ids.
- The exact CI reproduction check applies only where the skill grounds CI or the intake
  declares a command; `pr_eval` grounds a declared CI command and can be accepted without one.
- `pydantic>=2.7` is a core dependency; `jsonschema` joins the `dev` extra.
- The `adra-run` contract is 1.1.0, additive over 1.0.0: `run.started.rules` and
  `skill_origin`, `critic.verdict.filtered`, and `impact` on every finding; the schema and
  examples are regenerated.
- The Anthropic default model for every role is `claude-haiku-5-5` (was `claude-haiku-4-5`),
  read from the catalog; `config.py` holds no model literal.
- `pyyaml>=6` and `jsonschema>=4` are core dependencies (rules packs and playbook intake
  validation); `adra/data/*.json` ships as package data; `pyproject.toml` declares the
  `adra.skills` entry-point group.
- `ADRA_CLIENT_DIR` is read only by `load_settings`; a folder that holds a `pack.yaml` is
  also loaded as the first rules pack. `Settings()` defaults to the bundled suite without
  reading the environment.
- The language scan reads added lines only, locates each finding at `path:line`, classifies
  artifact kinds and takes per-path rules and leak patterns from the packs; context and
  removed lines never block.
- The `code_review` intake carries the pull request title as `objective`; the emulator pull
  request 101 run has 21 events (a fourth `tool.result`, the deletion scan).
- The critic deduplicates findings by category, message and location, and its draft
  language scan skips the draft's copy of the deterministic findings.
- An unknown skill name lists the available names.

### Fixed
- The hard-floor pattern no longer rejects "likely", which the `overclaim_language` item asks
  outputs to use.
- Provider keys were read from the process environment inside a run; models are now built
  from the run's settings, so concurrent runs cannot share keys.
- Tool commands ran through a shell (`ci_tools`) or without a timeout policy; every command
  is now an argv list under the allowlist, and a cancelled run kills its child processes.
- The CI skill script (`skills/adra-applied/scripts/run_ci.py`) ran its `--command` string
  through a shell. It now splits the string into argv the way the engine's command helper
  does (vendored `split_argv`, `program_name`, `resolve_program` and `ALLOWED_PROGRAMS` in `_common.py`,
  checked against the engine by `tests/test_skill_run_ci.py`), refuses a program outside
  the allowlist unless named with the repeatable `--allow-program`, resolves a bare program
  name on `PATH` only (never in the working directory, `PATHEXT` on Windows, as the
  engine's `resolve_program`), refuses a `.bat`/`.cmd` program with cmd.exe metacharacters
  on Windows, and reports a refused, unsplittable or not-found command as `ran: false`
  with the reason. `&&`, `|`, `;` and `>` are plain arguments; a
  multi-step CI sequence is one `run_ci.py` call per step. The test count also reads the
  pytest summary line.
- `docs/data-contract/03_run-record.md` described the old end-of-run record; it is rewritten
  from the code: the run store layout, the record written event by event and sealed, how each
  event type maps to the record and the summary, with file and line references.
- Docs that still said the core has no third-party dependency (docs index, frameworks, the
  standard library page, install guide, ADR-0003), that `.env` is loaded with
  `os.environ.setdefault`, or that the loop always spends `max_rounds` before escalating
  (architecture, methodologies, `pr_eval` use case, ADR-0002, ADR-0005) now match the run API.
- The README, the module map figure, the layered-design page and the judge and escalation
  methodology pages presented the judge as a governing stage of the loop; the loop never
  called it. They now describe it as the comparison API it is (ADR-0005 amendment).

## [0.06.000] · 2026-09-12

### Added
- **10 generic review rubric items** distilled from real review/validation practice
  (kept client-agnostic: no client names, data, or secrets in the engine; client-
  specific criteria live in a client suite via `ADRA_CLIENT_DIR` / consumer playbooks):
  - `fixed_by_deletion` (BLOCKER) - a finding answered by deleting the artifact.
  - `over_deletion_regression` (BLOCKER, deterministic) - a scoped diff also removes
    unrelated declared keys, silently changing behavior (governed source -> file fallback).
  - `feature_self_activates` (BLOCKER) - ships `enabled: true` and turns on in prod on merge.
  - `validated_config_mismatch` (MAJOR) - the validated config is not the shipped one.
  - `premise_vs_prod` (MAJOR) - validate a change's premises against prod when its output
    is not yet deployed.
  - `aggressive_threshold_no_fallback` (MAJOR) - threshold tighter than the real
    distribution, no fallback.
  - `driver_collect_oom` (MAJOR) - full-table `toPandas`/`collect` (serverless OOM); do
    not flag ML fit/predict or small-aggregate pandas.
  - `temporary_exception_not_fix` (MAJOR) - a temporary exception is not a resolution and
    invalidates anything validated against current state.
  - `warm_cache_not_evidence` (MAJOR) - a warm-cache "it worked" is not proof of access.
  - `conflicting_reference_values` (MAJOR) - multiple conflicting sources for one value.
- Tests: `tests/test_rubric_additions.py`.

## [0.05.000] · 2026-09-12

### Added
- **Precision/recall controls for the semantic critic** (validated 2026 patterns):
  - `ADRA_CRITIC_RUNS` (>1) aggregates several independent semantic critic passes and
    unions their candidates (self-consistency; higher recall).
  - `ADRA_REFUTE=1` adds a **refutation gate** (the Refute-or-Promote "kill mandate"):
    an adversarial pass tries to DISPROVE each semantic candidate, and only survivors
    are kept (higher precision). Deterministic findings (the hard floor) are never
    refuted. Prompt: `adra/prompts/refute.md`.
  - New `refute` flow role (`ADRA_MODEL_REFUTE`) so the refuter can be a different model
    family than the critic (Cross-Model Critic, to catch correlated blind spots).
- Critic findings are now **ranked most-severe first**.
- Tests: `tests/test_critic_precision.py` (ensemble aggregation, refutation gate,
  offline no-op, severity ranking, backward-compatible single pass).

### Notes
- Defaults are unchanged (`critic_runs=1`, `refute=0`): existing behavior and the
  offline `mock` path are identical; the new gates activate only when enabled with a
  real provider. Basis: 2026 research on multi-agent review precision (Refute-or-Promote,
  arXiv 2604.19049) and LLM false-positive reduction (ICSE 2026, arXiv 2601.18844).

## [0.04.001] · 2026-09-11

### Changed
- **ADR-0067 content sweep:** every em-dash across the README, the changelog, the engine code and
  its docstrings, the prompts, the offline mock's canned answers, the artifact templates the skills
  write (the decide skill's route table and owner line, the experiment and improve pages), the
  bundled Northwind suite, the CLI, the docs, the diagram sources and images, and the adra-applied
  skill, replaced by the punctuation the sentence needs; wording untouched. `scripts/check_content.py`
  guards em-dash and emoji and lists arrows in prose for review; `tests/test_content_guard.py` runs
  it with the offline suite. Found while the ADRA diffusion package captured the decide artifact
  from the console (issue #30).

## [0.04.000] · 2026-06-26

### Added
- **PyPI publishing** (ADR-0061): `.github/workflows/publish-pypi.yml` builds sdist+wheel
  and publishes via **PyPI Trusted Publishing (OIDC)** on a published GitHub Release; no
  stored token. `pip install adra` once the first release is published.
- **`docs/` wiki** (ADR-0056): a navigable 65-file documentation site (architecture /
  frameworks / methodologies / guides / use-cases / data-contract / security).

### Fixed
- **Judge `compare()` swap-and-average is now real**: both artifacts are scored head-to-head
  in one prompt, re-scored with the order reversed, and averaged; a winner is
  `position_consistent` only when stable under the swap (was a no-op re-run before).
- **Critic `unverifiable_no_access`** blocker now fires: it scans all grounding for an
  `sql_probe` result with a preflight and no rows (was keyed on a name probes never use).
- **CLI `pr-eval --repo`** is now wired into `load_settings(repo_path=…)` (was a no-op).
- **`max_tokens`** is forwarded to pydantic-ai via `model_settings`; `temperature` is
  deliberately not pinned (some current models reject a non-default temperature).
- **`document --type methodology`** now produces a `Methodology_*` page (was falling through).
- Access preflight documented consistently as **8 checks** (matches `sql_tools.PREFLIGHT`).

### Changed
- Public-release hardening: docs scrubbed of internal/private references; unimplemented
  connector-phase security controls relabeled as planned; README synced to the engine
  (pydantic-ai, `adra[llm]`, httpx GitHub connector, config-only providers).

## [0.03.000] · 2026-06-26

### Added
- **Connector layer** (`adra/connectors/`): one Protocol family (`RepoProvider` /
  `DataProvider`) + a factory wired from a client binding. Read-only by default; writes gated.
- **Real GitHub connector** (REST over httpx): read PRs + their unified diff, list PRs, create
  issues, comment on PRs (writes gated). CLI: `adra github-review owner/repo <pr#>
  [--skill code_review|pr_eval] [--post --external]`.
- **Offline emulator** (`adra/connectors/emulator.py`): 4 multi-industry synthetic PRs
  (fintech / ecommerce / healthtech / logistics, with planted flaws) + a seeded SQLite
  warehouse. CLI: `adra emu list|review`.
- `github` extra (httpx); connector tests (now 14 total).

## [0.02.000] · 2026-06-26

### Added
- **Real multi-provider LLM layer.** A provider factory behind the `ChatModel` seam:
  Anthropic (native SDK) + OpenAI-compatible (`openai`, `groq`, `xai`, `mistral`, `deepseek`,
  `openrouter`, `together`) + **local/free** (`ollama` / LM Studio / vLLM), plus any other
  OpenAI-compatible endpoint via `ADRA_BASE_URL`/`ADRA_API_KEY`. Provider auto-detects from
  whichever API key is present.
- **Per-role model routing** (`ModelRouter`): `plan` / `generate` / `critic` / `judge` can
  each run a different model/provider (`ADRA_MODEL_<ROLE>`), so one run orchestrates across
  providers; each step records which model ran it (provenance).

### Changed
- `mock` is now explicitly the **offline-only** lane (zero keys; the deterministic floor
  carries the verdict), not the semantic layer. ADR-0003 rewritten to reflect the
  multi-provider factory (not a reduction).

## [0.01.000] · 2026-06-26

Initial engine cut: the client-agnostic, deterministic-first adversarial-validation core.

### Added
- **Engine (`adra/`)**: the adversarial loop `plan → ground → generate → CRITIC → revise →
  escalate`, six skills (`code_review`, `pr_eval`, `experiment`, `improve`, `document`,
  `decide`), the shared typed **rubric**, the blocking two-pass **critic** (deterministic
  hard-floor + LLM semantic), the **LLM-as-judge** with swap-and-average + reference
  anchoring, the immutable **provenance** run record, and deterministic **tools**
  (`git`, `ci`, `bundle`, `lang`, `discovery`, `sql`).
- **Provider seam (`adra/llm.py`)**: a tiny ADRA-owned `ChatModel` interface with a
  deterministic offline `MockChatModel` and a native-SDK `AnthropicChatModel`, **no
  agent framework**; the orchestrator is a hand-rolled deterministic state machine.
- **Client-agnostic grounding**: `ADRA_CLIENT_DIR` / `Settings.client_dir` select the
  active client's governance suite; bundled fictional client **Northwind Data Platform**
  (`adra/clients/synthetic/northwind/`: conventions, CI standards, glossary, 8 ADRs, 5
  anonymized incident cases).
- **CLI (`adra`)**: `review`, `pr-eval`, `experiment`, `improve`, `document`, `decide`.
- **Docs (`docs/`)** + **references (`refs/`)** (annotated bibliography + papers) +
  **engine ADRs (`docs/adr/`)**.
- Runs fully **offline with no API key**; **11/11 tests pass**; offline demo green.

### Notes
- Real platform connectors (GitHub via `githubkit`, Azure DevOps REST, Databricks SDK,
  Azure) and the offline **emulator** land in the next phase (see `wip/adra/plan.md`).
