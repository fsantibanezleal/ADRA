"""The adversarial rubric: a single, shared source of truth for the criteria.

Each :class:`RubricItem` is a concrete adversarial check, learned from a real
incident in our history. The rubric is consumed in two places so the "what we
check" never diverges between code and prompts:

- :func:`deterministic_findings`: the items whose ``kind == "deterministic"`` are
  enforced mechanically by the critic (the hard floor).
- :func:`prompt_block`: the items applicable to a skill are rendered into the
  critic's system prompt, so the LLM pass attacks the *same* criteria.

``applies_to`` is empty for cross-cutting items (they apply to every skill).
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass

from adra.state import Finding, Severity, finding


@dataclass(frozen=True)
class RubricItem:
    """One adversarial criterion.

    Attributes:
        id: Stable identifier, e.g. ``"stale_merge_base"``.
        title: Short label.
        severity: How serious a violation is.
        category: Machine label shared with :class:`~adra.state.Finding`.
        kind: ``"deterministic"`` (a tool or the critic settles it) or
            ``"semantic"`` (the LLM critic must judge it).
        applies_to: Skills this item applies to; empty tuple == all skills.
        method: How to check it, the operational depth, also shown to the LLM.
        incident: The real case it was learned from.
        impact: What goes wrong when a violation ships (the report's Impact column).
    """

    id: str
    title: str
    severity: Severity
    category: str
    kind: str
    applies_to: tuple[str, ...]
    method: str
    incident: str
    impact: str = ""

    def to_finding(self, evidence: str = "", source: str = "critic",
                   location: str = "") -> Finding:
        return finding(self.severity, self.category, f"{self.title}: {self.method}",
                       evidence=evidence, source=source, rubric_id=self.id,
                       impact=self.impact, location=location)


_BASE: tuple[RubricItem, ...] = (
    RubricItem(
        "stale_merge_base", "Stale merge-base", Severity.MAJOR, "merge-base",
        "deterministic", ("pr_eval",),
        "Compute the merge-base and commits-behind vs `main`; a branch behind a fresh "
        "`main` must be rebased/recreated before review.",
        "CASE-2024-031: a stale-base PR dropped a notebook and bundle resources (ADR-0002)."),
    RubricItem(
        "destructive_deletions", "Hidden deletions", Severity.BLOCKER, "destructive",
        "deterministic", ("pr_eval", "code_review"),
        "Every file deletion in the diff must be explicitly intended; stale-base diffs "
        "silently remove notebooks / resources.",
        "CASE-2024-031: an unintended notebook deletion via a stale-base diff (ADR-0002)."),
    RubricItem(
        "dropped_bundle_resource", "Dropped bundle resource", Severity.BLOCKER, "bundle",
        "deterministic", ("pr_eval",),
        "Renames away from `.yml` (e.g. `.yml.t`) drop a resource from the DAB bundle; "
        "schemas / volumes / jobs must stay `.yml`.",
        "CASE-2024-031: resources renamed to .yml.t left the bundle (ADR-0003)."),
    RubricItem(
        "bundle_validate", "Bundle validation", Severity.BLOCKER, "bundle",
        "deterministic", ("pr_eval",),
        "Validate with the build's own tool: `databricks bundle validate -t <env>` "
        "must return Validation OK.",
        "ADR-0003 / ci-standards: bundle changes must pass `bundle validate`."),
    RubricItem(
        "exact_ci_repro", "Exact CI command reproduced", Severity.MAJOR, "ci",
        "deterministic", ("code_review", "pr_eval"),
        "A 'green' verdict requires reproducing the exact CI command, not an "
        "approximation; otherwise the build state is unverified.",
        "CASE-2024-047: a coverage failure understood only by running the exact CI command (ADR-0001)."),
    RubricItem(
        "zero_tests_no_data", "Zero tests / no coverage data", Severity.BLOCKER, "coverage",
        "deterministic", ("code_review",),
        "0 collected tests makes coverage report no data; product logic must be "
        "importable (non-notebook) and exercised by a discoverable test.",
        "CASE-2024-047: `unittest discover` collected 0 tests → coverage exit 1 (ADR-0004)."),
    RubricItem(
        "test_discoverability", "Test discoverability", Severity.MAJOR, "ci",
        "deterministic", ("code_review",),
        "Test files must match the CI discovery pattern (`test*.py` prefix); a "
        "`*_test.py` suffix file is never collected and is dead code.",
        "CASE-2024-047: a `*_test.py` suffix file was never collected (ADR-0004)."),
    RubricItem(
        "unverified_claim", "Claim without a second method", Severity.MAJOR, "unverified",
        "deterministic", (),
        "Don't infer, diagnose: a cause or outcome asserted without a second-method "
        "proof is rejected; verify with an independent method or say 'unknown'.",
        "ADR-0001: causes asserted without a second-method proof."),
    RubricItem(
        "unverifiable_no_access", "Unverifiable 'no access'", Severity.MAJOR, "access",
        "deterministic", ("experiment",),
        "Never declare 'no access' to a catalog without exhausting the 8-point "
        "profile / warehouse / grants preflight.",
        "CASE-2024-052: 'no access' concluded on a profile/env mismatch (ADR-0005)."),
    RubricItem(
        "conclusion_beyond_evidence", "Conclusion beyond the evidence", Severity.MAJOR,
        "evidence", "semantic", ("experiment",),
        "Conclude only what the probe rows support; if a conclusion needs live data "
        "you do not have, say so explicitly and stop. Record discarded hypotheses too.",
        "CASE-2024-058: a 'missing data' claim was a config typo, found only on live verification (ADR-0001)."),
    RubricItem(
        "convention_conformance", "Convention conformance", Severity.MAJOR, "conformance",
        "semantic", ("pr_eval", "improve"),
        "A change is defensible only against an existing repo convention or a measured "
        "gap; cite a concrete precedent already present in the repo.",
        "CASE-2024-061: a cadence change justified against an existing precedent (ADR-0008)."),
    RubricItem(
        "contract_drift", "Contract drift", Severity.MAJOR, "contract",
        "semantic", ("code_review", "pr_eval"),
        "Flag changes that widen or narrow a public contract: a UC table schema, a "
        "function signature, a job output, a data-contract column.",
        "ADR-0006: silent schema changes break downstream consumers."),
    RubricItem(
        "swallowed_error", "Swallowed error", Severity.MAJOR, "error-handling",
        "semantic", ("code_review",),
        "Flag silently swallowed exceptions / timeouts / retries that a caller relies "
        "on, and broad excepts that hide failures.",
        "Recurring: swallowed timeouts hide partial pipeline failures."),
    RubricItem(
        "minimum_functional", "Filler beyond minimum-functional", Severity.MINOR,
        "minimum-functional", "semantic", ("improve", "code_review"),
        "Keep only what advances the result; prove removed code is dead (not collected "
        "/ unreferenced) rather than asserting it; prune filler even from a standard.",
        "CASE-2024-047 / ADR-0008: a dead suffix test file removed once proven uncollected."),
    RubricItem(
        "blast_radius", "Blast radius / reversibility", Severity.MAJOR, "risk",
        "semantic", ("decide", "pr_eval"),
        "Assess blast radius: shared CI templates, cross-domain libraries, prod data, "
        "irreversible ops. Prefer the smallest-scope, reversible route; name the rollback.",
        "CASE-2024-061: editing shared ndp-ci templates affects every consuming repo (ADR-0008)."),
    RubricItem(
        "language_leak", "Language / AI-session leak", Severity.BLOCKER, "session-leak",
        "deterministic", (),
        "Everything written to disk is English; nothing reveals AI authorship "
        "(no 'Claude', 'co-authored-by', etc.). Scrub before any commit / PR / doc.",
        "conventions.md / ADR-0006: binding rule; real leaks have occurred."),
    RubricItem(
        "overclaim_language", "Overclaiming decision-support output", Severity.MAJOR, "framing",
        "semantic", ("document", "code_review", "experiment"),
        "Decision-support outputs must not claim to 'detect', 'predict', 'guarantee' or "
        "'prevent' an outcome; frame as likelihood / risk / recommendation with its evidence.",
        "ADR-0007: outputs are decision support, not guaranteed event detection."),
    RubricItem(
        "fixed_by_deletion", "Fixed by deletion", Severity.BLOCKER, "destructive",
        "semantic", ("pr_eval", "code_review"),
        "A review finding answered by DELETING the artifact instead of correcting it "
        "removes the defect from view without resolving it; reopen it and require a real fix.",
        "Recurring: a flagged file was deleted between review rounds, making the defect unreviewable."),
    RubricItem(
        "over_deletion_regression", "Over-deletion regression", Severity.BLOCKER, "destructive",
        "deterministic", ("pr_eval",),
        "A diff scoped for one change that also removes unrelated declared keys "
        "(catalog / config entries) can silently change behavior (a governed source "
        "falling back to a file); resolve every removed key across the before/after revisions.",
        "Recurring: a change deleted unrelated catalog lines, silently reverting UC tables to CSV."),
    RubricItem(
        "feature_self_activates", "Feature self-activates in prod", Severity.BLOCKER, "risk",
        "semantic", ("pr_eval", "code_review"),
        "A new feature that ships enabled by default (e.g. `enabled: true` with an "
        "unconditional runner) turns itself on in production on merge; new behavior must be "
        "off by default and enabled deliberately.",
        "Recurring: a reconciliation feature shipped `enabled: true` and activated in prod on deploy."),
    RubricItem(
        "validated_config_mismatch", "Validated config is not the shipped config", Severity.MAJOR,
        "evidence", "semantic", ("pr_eval", "experiment"),
        "The configuration that was validated must be the one that ships; a green result for "
        "config A does not vouch for a different config B present in the diff.",
        "Recurring: the shipped configuration differed from the one the tests validated."),
    RubricItem(
        "premise_vs_prod", "Validate premises, not just output", Severity.MAJOR, "evidence",
        "semantic", ("experiment", "pr_eval"),
        "When a change's output is not yet in production, validate its PREMISES against "
        "production data (the tables / ranges / latencies it assumes), not its absent output.",
        "Recurring: a data-correctness check validated the PR's premises because its output was not yet deployed."),
    RubricItem(
        "aggressive_threshold_no_fallback", "Aggressive threshold, no fallback", Severity.MAJOR,
        "risk", "semantic", ("code_review", "pr_eval"),
        "A threshold set tighter than the real data distribution, with no safety fallback, "
        "silently drops valid data (a 90-minute cap when the measured median is 139); check the "
        "threshold against the measured distribution and a fallback path.",
        "Recurring: a freshness cap below the measured median left the compute set empty with no fallback."),
    RubricItem(
        "driver_collect_oom", "Full-table collect / toPandas", Severity.MAJOR, "efficiency",
        "semantic", ("code_review",),
        "`SELECT *` then `.toPandas()` / `.collect()` of a fact table (especially on serverless) "
        "risks a driver OOM; aggregate in Spark and materialize only the small result. Do NOT "
        "flag ML `.fit` / `.predict` or small-aggregate pandas.",
        "Recurring: a fact table pulled to the driver via toPandas on serverless."),
    RubricItem(
        "temporary_exception_not_fix", "Temporary exception is not a fix", Severity.MAJOR, "risk",
        "semantic", ("decide", "pr_eval"),
        "A temporary exception (a firewall carve-out, a disabled check, a manual grant) is not a "
        "fix; it expires and it invalidates anything validated against the current state. Name the "
        "real fix and the deadline.",
        "Recurring: a temporary access exception was treated as a resolution."),
    RubricItem(
        "warm_cache_not_evidence", "Warm-cache 'it worked' is not evidence", Severity.MAJOR, "access",
        "semantic", ("experiment",),
        "A 'it worked a minute ago' result on a warm warehouse is a cache hit, not proof of "
        "access nor a bound on impact; re-verify on a cold path before concluding.",
        "Recurring: warm-cache reads were mistaken for partial-access evidence."),
    RubricItem(
        "conflicting_reference_values", "Conflicting references for one value", Severity.MAJOR,
        "evidence", "semantic", ("decide", "experiment", "document"),
        "Multiple conflicting sources for a single value (operator vs config vs control system) "
        "mean the value is unresolved; reconcile them and name the authoritative one.",
        "Recurring: one setpoint had three conflicting documented values."),
    # --- wave 2 (I-24): engineering items -----------------------------------------------
    RubricItem(
        "schema_change_by_alter", "Schema change by ALTER", Severity.MAJOR, "schema",
        "deterministic", ("code_review", "pr_eval"),
        "A new or changed column goes into the declared table schema and the job's own schema "
        "evolution (merge with schema evolution), never an in-place `ALTER TABLE` that the "
        "declared schema and the other environments do not know about.",
        "Recurring: an ALTER TABLE run by hand left the declared schema and the other "
        "environments behind the table."),
    RubricItem(
        "timezone_naive_datetime", "Timezone-naive timestamp", Severity.MAJOR, "time",
        "deterministic", ("code_review", "pr_eval"),
        "Timestamps are timezone-aware (`datetime.now(timezone.utc)`); `datetime.now()` "
        "without a zone, `utcnow()` and `utcfromtimestamp()` produce naive values that shift "
        "windows by the host's offset.",
        "Recurring: a naive local timestamp shifted a daily window by the server's offset."),
    RubricItem(
        "job_dependency_order", "Job dependency order", Severity.MAJOR, "orchestration",
        "semantic", ("code_review", "pr_eval"),
        "A job that reads another job's output must depend on it (a task dependency or a "
        "trigger on its completion), not on a clock offset that assumes the upstream run "
        "already finished.",
        "Recurring: a consumer scheduled 30 minutes after its producer read a partial table "
        "on a slow day."),
    RubricItem(
        "schedule_change", "Schedule change", Severity.MINOR, "orchestration",
        "deterministic", ("code_review", "pr_eval"),
        "A cron or schedule expression added or changed alters a cadence consumers rely on; "
        "confirm the new cadence with them and with the compute it needs.",
        "Recurring: a cadence change doubled the cost of a job and starved a consumer."),
    RubricItem(
        "idempotent_write_key", "Idempotent write key", Severity.MAJOR, "data-integrity",
        "semantic", ("code_review", "pr_eval"),
        "A write that can run twice (a retry, a replay, a backfill) must be keyed (merge on "
        "a business key, or overwrite of a partition); a plain append duplicates rows.",
        "Recurring: a retried append doubled a day of rows."),
    RubricItem(
        "personal_notification_recipient", "Personal notification recipient", Severity.MAJOR,
        "operations", "deterministic", ("code_review", "pr_eval"),
        "Failure notifications go to a group or a configured variable, never a personal "
        "mailbox that silently stops receiving when its owner moves on.",
        "Recurring: failure alerts went to the mailbox of a person who had left the team."),
    RubricItem(
        "ignored_path_committed", "Path the ignore rules must exclude", Severity.MINOR,
        "hygiene", "deterministic", ("code_review", "pr_eval"),
        "Local environment files, caches, virtual environments and logs (`.env`, "
        "`__pycache__`, `*.pyc`, `.venv`, `*.log`) never enter the repository; add the "
        "ignore rule and drop them from the change.",
        "Recurring: a committed environment file carried local settings into the repository."),
    RubricItem(
        "ci_time_margin", "CI time margin", Severity.MINOR, "ci",
        "deterministic", ("code_review", "pr_eval"),
        "The CI run keeps at least 20 % of its time limit free; a change that pushes the "
        "duration close to the limit turns the next small addition into a timeout.",
        "Recurring: a pipeline crept to within seconds of its limit and then failed "
        "intermittently."),
    RubricItem(
        "source_read_grant", "Read grant of a new source", Severity.MAJOR, "access",
        "semantic", ("code_review", "pr_eval"),
        "A change that reads a new source table needs the production run identity's read "
        "grant on it checked before promotion; the developer's own access proves nothing "
        "about the job's.",
        "Recurring: a promoted job failed on its first production run for a missing grant."),
    # --- wave 2 (I-24): model items -----------------------------------------------------
    RubricItem(
        "model_leakage", "Target leakage", Severity.BLOCKER, "model",
        "semantic", ("code_review", "pr_eval", "experiment"),
        "No feature may carry the target or information from after the prediction time "
        "(a rebuilt target, a future-window aggregate, a post-event field).",
        "Recurring: a feature rebuilt from the target made offline scores unreachable live."),
    RubricItem(
        "temporal_split", "Temporal split", Severity.MAJOR, "model",
        "deterministic", ("code_review", "pr_eval", "experiment"),
        "Time-ordered data is split by time (train before validation before test, "
        "`shuffle=False` or a time-based splitter); a random split lets the future train the "
        "model.",
        "Recurring: a shuffled split of time series data overstated accuracy."),
    RubricItem(
        "champion_gate", "Champion gate", Severity.MAJOR, "model",
        "semantic", ("code_review", "pr_eval", "experiment"),
        "A new model replaces the current one only after beating it on the same recent "
        "evaluation window with the same metric; a better score on a different window is not "
        "a gate.",
        "Recurring: a challenger promoted on a different window underperformed the champion."),
    RubricItem(
        "drift_monitoring", "Drift monitoring", Severity.MINOR, "model",
        "semantic", ("code_review", "pr_eval", "experiment"),
        "A deployed model has input and output drift monitoring with a threshold and an "
        "owner; without it the model degrades silently.",
        "Recurring: a model's inputs drifted for weeks before anyone noticed."),
    RubricItem(
        "reproducibility_seed", "Reproducible randomness", Severity.MINOR, "model",
        "deterministic", ("code_review", "pr_eval", "experiment"),
        "Random splits and randomized estimators set `random_state`, so a result can be "
        "reproduced and two runs compared.",
        "Recurring: two runs of the same training could not be compared for an unset seed."),
    # --- wave 2 (I-23): skeleton skill items --------------------------------------------
    RubricItem(
        "data_check_failed", "Data check failed", Severity.MAJOR, "data-quality",
        "deterministic", ("data_validation",),
        "Every declared data check (row count, nulls, uniqueness, range, freshness) passes on "
        "the provider's data; a failing check names the table, the column and the measured "
        "value.",
        "Recurring: a null key column reached a report unnoticed."),
    RubricItem(
        "job_run_failures", "Job run failures", Severity.MAJOR, "operations",
        "deterministic", ("production_health",),
        "A job's recent runs succeed and keep their usual duration; failures or a duration "
        "far above the median are reported with the run ids.",
        "Recurring: an hourly job failed every third run for days."),
    RubricItem(
        "cost_threshold_exceeded", "Cost above threshold", Severity.MAJOR, "cost",
        "deterministic", ("cost_review",),
        "A resource's latest daily cost stays within the threshold over its recent median; a "
        "jump is reported with the day, the resource and both values.",
        "Recurring: a configuration change doubled a resource's daily cost."),
)

# What goes wrong when a violation ships: the Impact column of the review report.
_IMPACT: dict[str, str] = {
    "stale_merge_base": "The merge replays an old base and can revert work merged since.",
    "destructive_deletions": "Files, tables or public functions disappear; consumers break "
                             "and the loss may be unrecoverable.",
    "dropped_bundle_resource": "The resource leaves the deployed bundle and is removed from "
                               "the workspace on the next deploy.",
    "bundle_validate": "The bundle fails to deploy, or deploys a broken configuration.",
    "exact_ci_repro": "The build state is unverified; a red CI can merge as green.",
    "zero_tests_no_data": "Coverage reports no data and the CI fails, or the logic ships "
                          "untested.",
    "test_discoverability": "The test never runs; its checks give false confidence.",
    "unverified_claim": "A decision rests on an unproven cause and the real cause stays.",
    "unverifiable_no_access": "Work stops on a false 'no access' while the real problem is "
                              "a profile or grant mismatch.",
    "conclusion_beyond_evidence": "A conclusion the probes do not support drives the next "
                                  "change.",
    "convention_conformance": "The change diverges from the repository's convention and "
                              "costs every later reader.",
    "contract_drift": "Downstream consumers of the contract break without warning.",
    "swallowed_error": "Failures stay silent; partial results look complete.",
    "minimum_functional": "Filler grows the maintenance surface without advancing the result.",
    "blast_radius": "A failure reaches consumers beyond the change's scope and is hard to "
                    "roll back.",
    "language_leak": "Non-English content or AI-session markers reach a persisted artifact.",
    "overclaim_language": "Readers act on a guarantee the output cannot give.",
    "fixed_by_deletion": "The defect leaves the review without being fixed.",
    "over_deletion_regression": "Unrelated declared keys vanish and behavior silently "
                                "changes, for example a governed source falling back to a "
                                "file.",
    "feature_self_activates": "The feature turns itself on in production at merge.",
    "validated_config_mismatch": "The shipped configuration was never validated.",
    "premise_vs_prod": "The change rests on premises production does not hold.",
    "aggressive_threshold_no_fallback": "Valid data is dropped silently with no fallback path.",
    "driver_collect_oom": "The driver runs out of memory on a full-table collect.",
    "temporary_exception_not_fix": "The exception expires and the problem returns.",
    "warm_cache_not_evidence": "A cached result is taken as proof and the real path stays "
                               "unverified.",
    "conflicting_reference_values": "The value used is arbitrary among conflicting sources.",
    "schema_change_by_alter": "The declared schema and the other environments drift from "
                              "the table; the next deploy or rebuild loses the column.",
    "timezone_naive_datetime": "Windows and partitions shift by the host's offset; rows land "
                               "in the wrong day or hour.",
    "job_dependency_order": "A consumer reads a partial or stale output when its producer "
                            "runs late.",
    "schedule_change": "Consumers get data at a cadence they did not plan for; cost changes "
                       "with the run count.",
    "idempotent_write_key": "A retry or replay duplicates rows downstream.",
    "personal_notification_recipient": "Failure alerts stop reaching anyone when the person "
                                       "moves on.",
    "ignored_path_committed": "Local settings, secrets or build output leak into the "
                              "repository.",
    "ci_time_margin": "The next small change makes the CI time out intermittently.",
    "source_read_grant": "The job fails on its first production run for a missing grant.",
    "model_leakage": "Offline scores are unreachable in production; decisions rest on a model "
                     "that cannot perform.",
    "temporal_split": "Validation scores are inflated by future information.",
    "champion_gate": "A worse model replaces a better one.",
    "drift_monitoring": "The model degrades silently.",
    "reproducibility_seed": "Results cannot be reproduced or compared between runs.",
    "data_check_failed": "Bad data reaches consumers.",
    "job_run_failures": "Outputs go missing or late for the job's consumers.",
    "cost_threshold_exceeded": "Spend grows unnoticed.",
}

RUBRIC: tuple[RubricItem, ...] = tuple(
    dataclasses.replace(item, impact=_IMPACT[item.id]) for item in _BASE)

_BY_ID = {item.id: item for item in RUBRIC}
DETERMINISTIC_IDS: frozenset[str] = frozenset(
    item.id for item in RUBRIC if item.kind == "deterministic")


def _active():
    """The rule set of the current run (``None`` outside a run): rubric overrides and
    additions from the run's rules packs, read when its settings were built."""
    from adra import runtime

    ctx = runtime.current()
    return getattr(ctx.settings, "rules", None) if ctx is not None else None


def get(item_id: str) -> RubricItem:
    """Return the rubric item with ``item_id`` (raises KeyError if unknown). Inside a run
    the run's rules packs apply (a disabled item is still returned; its findings are
    filtered out with the pack that disabled it)."""
    rules = _active()
    return rules.get(item_id) if rules is not None else _BY_ID[item_id]


def find(item_id: str) -> RubricItem | None:
    """Return the rubric item with ``item_id``, or ``None`` when it is not in the rubric."""
    rules = _active()
    return rules.find(item_id) if rules is not None else _BY_ID.get(item_id)


def builtin_for_skill(skill: str, kind: str | None = None) -> list[RubricItem]:
    """The built-in items applicable to ``skill`` (no pack applied)."""
    out = [it for it in RUBRIC if not it.applies_to or skill in it.applies_to]
    return [it for it in out if kind is None or it.kind == kind]


def for_skill(skill: str, kind: str | None = None) -> list[RubricItem]:
    """Items applicable to ``skill`` (cross-cutting items included; inside a run, with the
    run's rules packs applied).

    Args:
        skill: The skill name.
        kind: Optional filter, ``"deterministic"`` or ``"semantic"``.
    """
    rules = _active()
    if rules is not None:
        return rules.for_skill(skill, kind)
    return builtin_for_skill(skill, kind)


def render_block(items: list[RubricItem]) -> str:
    """Render rubric items for a prompt; each line names the id a finding must carry."""
    lines = []
    for it in items:
        tag = "MUST-BLOCK" if it.severity.is_blocking else "FLAG"
        lines.append(f"- [{tag}] `{it.id}` {it.title} · {it.method} (learned: {it.incident})")
    return "\n".join(lines)


def prompt_block(skill: str, ids: tuple[str, ...] | None = None) -> str:
    """Render the criteria applicable to ``skill`` (or exactly ``ids``, the rubric subset
    of a playbook) for injection into a prompt."""
    if ids is not None:
        return render_block([it for i in ids if (it := find(i)) is not None])
    return render_block(for_skill(skill))
