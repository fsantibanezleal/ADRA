# 06 · Pull requests, data probes and publishing

The shapes added on 2026-12-17 (improvements I-16, I-17, I-20, I-21, I-22): the pull request
model, re-review buckets, draft comments and the gated write operations, the HTTP transport
(retry and paging), experiment probes through a `DataProvider`, and page sets with the wiki
publisher. Every model is a pydantic model with `extra="forbid"` in
`adra/connectors/base.py` or `adra/publish.py`; the JSON examples are in
`tests/data/contracts_pr_publish.json`.

## The pull request model (`adra.connectors.base`)

| Model | Fields | Notes |
|---|---|---|
| `PullRequest` | `number`, `title`, `source_branch`, `target_branch`, `diff`, `files`, `author`, `body`, `url` (browser), `api_url` (REST), `head_sha`, `base_sha`, `is_draft`, `status` (`open`, `completed`, `abandoned`, `unknown`), `reviewers`, `threads`, `iterations`, `git_state`, `ci` | `url` is never the REST URL. `threads` and `iterations` are filled by `list_threads` and `list_iterations`. |
| `Reviewer` | `id`, `name`, `vote` (`approve`, `approve-with-suggestions`, `none`, `wait-for-author`, `reject`), `required` | Azure DevOps votes 10, 5, 0, -5, -10 map to those names. |
| `Thread` | `id`, `status`, `path`, `line`, `comments`, `web_url` | A thread is anchored at `path`/`line` of the new file when it is about a line. `settled` is true for `fixed`, `closed`, `wont-fix`, `by-design`. |
| `Iteration` | `id`, `head_sha`, `base_sha`, `created_at`, `description` | Azure DevOps iterations; for GitHub, the head commits in order. |
| `Diff` | `number`, `iteration`, `base_sha`, `head_sha`, `files` (`FileChange`: `path`, `change_type`, `old_path`, `lines` of `LineChange` `kind`/`old_line`/`new_line`/`text`, `skipped`, `skip_reason`) | `unified()` renders the unified diff the skills read. A file over the byte limit or binary is listed with `skipped=True` and its reason, never dropped. |
| `Check` | `name`, `kind` (`ci`, `policy`, `status`), `state`, `required`, `url` | Azure DevOps statuses and policy evaluations; GitHub check runs and combined status. |

Reads on every `RepoProvider`: `list_pull_requests`, `get_pull_request`, `list_threads`,
`list_iterations`, `get_diff`, `get_checks`, `health`. A provider without an operation raises
`OperationUnsupported` (it names the provider and the operation); a provider without a
credential raises `ConnectorUnavailable`.

## Writes are listed, gated and never called by a skill

`WRITE_OPERATIONS` lists every operation that changes remote state: `post_comment`,
`comment_on_pull_request` (deprecated on 2026-12-17: build a `DraftComment` and call
`post_comment`), `create_issue`, `vote`, `complete`, `set_auto_complete`,
`create_pull_request`, `link_work_item` and `publish` (`WikiPublisher.publish`). Each one is
refused unless the adapter was built with `allow_external=True` and a credential; the caller
puts its own gate (identity check, owner confirmation, allowed reviewer or work item) in front
of it. A run only proposes drafts: the test `tests/test_pr_lifecycle.py` drives every skill
through a provider that raises on any write.

| Draft or result | Fields |
|---|---|
| `DraftComment` | `id`, `run_id`, `pr_number`, `body`, `path`, `line`, `reply_to_thread`, `rubric_id`, `severity`, `kind` (`finding`, `summary`, `reply`), `fingerprint` |
| `PostedComment` | `draft_id`, `run_id`, `provider`, `pr_number`, `provider_id`, `thread_id`, `web_url`, `api_url`, `posted_at` |
| `CompletionOptions` | `merge_strategy` (`merge`, `squash`, `rebase`, `rebase-merge`), `delete_source_branch`, `transition_work_items`, `merge_commit_message` |
| `CompletionResult` | `number`, `status`, `merge_commit`, `web_url` |
| `WorkItemLink` | `number`, `work_item_id`, `web_url` |

`RunStore.post_comment(run_id, draft_id, provider)` posts one draft of a stored run and
appends the `PostedComment` to the sidecar `<runs_dir>/posts/<run_id>.jsonl`; the sealed record
itself never changes (ADR-0006 amendment of 2026-12-17).

GitHub has no auto-complete, work-item link, rebase-merge or iteration diff in its REST API:
those raise `OperationUnsupported`. The emulator implements every write in memory and records
each call, so the whole lifecycle runs offline.

## Re-review buckets

A review of a pull request with `PullRequestSource(re_review_of=<run_id>)` (or the intake key
`re_review_of`, or the CLI `--re-review`) compares its findings with the prior decided run of
the same pull request and provider. It is refused for another pull request or an unknown run.

- Matching is one to one by **rubric id, file and a content fingerprint** (the normalized text
  of the added line at the finding's location), never by line number alone.
- Every prior finding lands in `resolved` (file deleted, thread settled, or the content at its
  location changed) or `still_open` (it fires again, or its code is unchanged);
  `prior_count == len(resolved) + len(still_open)`, so no prior finding is dropped.
- Current findings that match none are `new`.
- `BucketEntry`: `rubric_id`, `severity`, `message`, `location`, `prior_location`,
  `fingerprint`, `reason`, `thread_id`, `thread_status`, `human_closed` (a person settled the
  thread while the finding still fires).

The buckets are stored in `run.decided.re_review` and rendered as the report section
`## Re-review` with `### Resolved`, `### Still open` and `### New`.

## The HTTP transport (`adra.connectors.transport`)

One helper serves the Azure DevOps and GitHub adapters.

- **Retry**: on 429, on 5xx and on a network error, only for an idempotent method (GET, HEAD,
  OPTIONS, PUT, DELETE) or a call marked idempotent; never for another 4xx and never for a
  non-idempotent write (POST, PATCH). Backoff is `min(max_delay, base * 2**(n-1) * (1 + jitter
  * u))`; `Retry-After` is honored on 429 and 503 up to `max_retry_after_s`. Defaults:
  `RetryPolicy(max_attempts=4, base_delay_s=0.5, max_delay_s=30, jitter=0.25,
  max_retry_after_s=300)`. A call that still fails raises `ProviderHTTPError` (status, method,
  path, attempts).
- **Paging**: Azure DevOps follows the `x-ms-continuationtoken` response header (sent back as
  `continuationToken`), then `nextSkip`/`nextTop`, then `$top`/`$skip`; GitHub follows
  `Link: rel="next"`. A cap (`page_cap`, default 5000 items) stops paging and the result says so
  (`PagedList.truncated=True`, reported in the run detail); paging never truncates silently.

## Experiment probes through a DataProvider

`Settings.data_provider` (an instance, or a data binding built with the settings' credential
sources; CLI `--data`) is the only path to data. The experiment plan stops the run before
grounding with `DataProviderMissing` naming that setting when none is configured (an
experiment whose probes all carry a `fixture` replays them through `ReplayData`).

| Shape | Fields |
|---|---|
| `ProbeSpec` | `id` (`p01`... for intake probes, `m01`... for probes the model planned), `sql` (one read-only statement), `purpose`, `fixture`, `origin` (`intake`, `model`) |
| probe result (`ToolResult`, tool `data_probe`) | success: `data.columns`, `data.rows`, `data.row_count`; failure: `ran=False`, `reason="<kind>: <message>"`, `data.failure = {kind, message}` with kind `refused`, `permission`, `timeout`, `cli_error` or `error`, and **no** `rows` or `row_count` key |

A statement that is not one read-only statement is refused before it reaches the provider. A
permission failure carries the `unverifiable_no_access` finding with the access preflight.
Hypotheses are written after the probes; a failed probe reaches the model and the pages marked
`FAILED` with its reason, never as zero rows.

## Page sets and the wiki publisher (`adra.publish`)

`experiment` and `document` runs propose a `PageSet`, stored in `run.decided.page_set`:

| Model | Fields |
|---|---|
| `PageSet` | `root`, `title`, `parent` (`<root>.md`), `versions` (`<root>/vNN.md`), `synthesis` (`<root>/synthesis.md`), `assets` |
| `Page` | `path`, `title`, `kind` (`parent`, `version`, `synthesis`), `content` |
| `Asset` | `name` (starts with `<root>-`, unique), `title`, `media_type`, `content`, `encoding` (`text`, `base64`) |
| `PublishPlan` | `id`, `publisher`, `target`, `page_set`, `actions` (`create`, `update`, `unchanged` per page, asset and ordering file), `order` (`OrderChange`: `folder`, `created`, `before`, `after`, `added`), `base_version`, `created_at` |
| `PublishResult` | `plan_id`, `publisher`, `target`, `written`, `order`, `commit`, `published_at` |

The experiment root is `<date>-<slug>`, its assets are the CSV of each probe that ran
(`<root>-vNN-<probe>.csv`). `WikiPublisher.plan` reads only; `publish` applies one plan and
raises `PublishConflict` when the target changed since the plan (`base_version`).

Ordering rules (`.order`, one entry per line, the page file name without `.md`):

- entries are only appended at the end; an entry is never reordered or removed, whether the set
  owns the page or not;
- a re-publish updates only the set's own pages and assets;
- a wiki without an ordering file gets one only for the folder the set owns (`<root>/`); the
  folder that holds the parent page is appended to only when it already has one.

Publishers: `LocalFilesystemPublisher` (a folder; `base_version` is a digest of the files it
read) and `AzureDevOpsWikiPublisher` (a project or code wiki: Wikis - Get gives its backing
repository `repositoryId`, its published branch `versions[0].version` and, for a code wiki, the
folder `mappedPath` that every page path is placed under; published as one push whose
`oldObjectId` is the head read at plan time). A wiki that lists no published version is
`ConnectorUnavailable`; a caller may name the branch instead.

## Contract version

`adra-run` 1.2.0 (additive): `FindingRecord.fingerprint`; `run.decided.findings` (the final
finding set with fingerprints), `drafts`, `re_review` and `page_set`. A 1.1 reader that ignores
unknown fields reads a 1.2 record.

## Shapes not verified against the provider documentation

Read on 2026-12-17 and verified: Azure DevOps REST 7.1 pull requests, threads, iterations,
iteration changes, items (`includeContent`), refs, statuses, policy evaluations, pushes, work
items (JSON patch); GitHub REST 2022-11-28 pulls, review comments, reviews, merge, check runs,
combined status. Not verified (the page could not be read or shows the shape only as an image),
so each is an open question for the first live run:

- the Azure DevOps wiki attachment endpoint and the wikis-get response (the adapter publishes
  assets through the Git push into `.attachments/` instead);
- the exact `x-ms-continuationtoken` header name on every list endpoint;
- the `.order` line format beyond "one page name per line";
- the browser URL built as `repository.webUrl + /pullrequest/<id>` (with `?discussionId=` for a
  thread);
- `lastMergeSourceCommit` as the required field of a completion, the zero GUID that turns
  auto-complete off, and the `ArtifactLink` relation and attribute names of a work-item link;
- GitHub iterations taken from `pulls/<n>/commits`;
- the wiki page path mapping (a space as `-`, a hyphen as `%2D`).
