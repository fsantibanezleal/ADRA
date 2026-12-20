"""Skeleton skills over a DataProvider (improvement I-23): ``data_validation``,
``production_health`` and ``cost_review``.

Each one is registered through the skill registry (origin ``built-in skeleton``), so the
six built-in names stay as they are. Each has:

- a **typed intake** (a pydantic model): a bad value or an identifier that is not a plain
  name refuses the run at plan, naming the field; an empty intake runs the generic example
  (the emulator's seeded tables), and the plan says which one ran (``intake``: ``example``
  or ``given``);
- **grounding through registry tools** that read the run's DataProvider
  (:data:`adra.tools.registry.DATA_TOOLS`); without a DataProvider the run stops at plan
  with :class:`DataProviderMissing`;
- a **rubric subset** the critic attacks (``rubric_ids``);
- a **report**: the shared review report plus one row per check (a failed statement shows
  its reason, never an empty result).

A rules pack specializes one with a playbook (``playbooks/*.yaml``) over the same tools.
"""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from adra import report, rubric
from adra.connectors.base import DataProviderMissing
from adra.llm import invoke_text
from adra.nodes import Node
from adra.skills.base import GroundStep, Skill
from adra.state import RunState
from adra.tools.data_tools import ident
from adra.tools.registry import TOOLS
from adra.utils import parse_json

SKELETON_ORIGIN = "built-in skeleton"


class _Intake(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _plain(value: str, what: str) -> str:
    return ident(value, what)


class Check(_Intake):
    """One data check of ``data_validation``."""

    kind: Literal["row_count", "not_null", "unique", "range", "freshness"]
    column: str | None = None
    min: float | None = None
    max: float | None = None
    min_rows: int | None = Field(default=None, ge=0)
    max_age_hours: float | None = Field(default=None, gt=0)

    @field_validator("column")
    @classmethod
    def _column(cls, v: str | None) -> str | None:
        return None if v is None else _plain(v, "column identifier")


class DataValidationIntake(_Intake):
    table: str = "payments_settlement"
    checks: list[Check] = Field(default_factory=lambda: [
        Check(kind="row_count", min_rows=1), Check(kind="not_null", column="status"),
        Check(kind="unique", column="id"), Check(kind="range", column="amount", min=0)])

    @field_validator("table")
    @classmethod
    def _table(cls, v: str) -> str:
        return _plain(v, "table identifier")


class ProductionHealthIntake(_Intake):
    table: str = "job_runs"
    job: str | None = None
    max_failure_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    duration_factor: float = Field(default=2.0, gt=1.0)

    @field_validator("table", "job")
    @classmethod
    def _names(cls, v: str | None) -> str | None:
        return None if v is None else _plain(v, "identifier")


class CostReviewIntake(_Intake):
    table: str = "cost_daily"
    threshold: float = Field(default=1.5, gt=1.0)
    window_days: int = Field(default=7, ge=1, le=366)

    @field_validator("table")
    @classmethod
    def _table(cls, v: str) -> str:
        return _plain(v, "table identifier")


_CHECK_TOOL = {"row_count": "data_row_count", "not_null": "data_null_check",
               "unique": "data_unique_check", "range": "data_range_check",
               "freshness": "data_freshness"}


class DataSkeletonSkill(Skill):
    """The shared loop of the three skeletons; a subclass declares its intake and steps."""

    intake_model: type[_Intake] = _Intake
    title = ""
    prompt = ""

    def _validated(self, state: RunState) -> tuple[_Intake, bool]:
        given = {k: v for k, v in (state.intake or {}).items()
                 if k not in ("intended_change", "re_review_of")}
        try:
            return self.intake_model(**given), not given
        except ValidationError as exc:
            err = exc.errors()[0]
            field = ".".join(str(p) for p in err.get("loc", ())) or "intake"
            raise ValueError(f"the intake of {self.name} is invalid: {field}: "
                             f"{err.get('msg', '')}") from None

    def steps(self, intake: Any) -> list[tuple[str, str, dict[str, Any]]]:  # pragma: no cover
        raise NotImplementedError

    def plan(self, model, settings, state: RunState) -> dict[str, Any]:
        from adra.connectors import data_provider_of

        intake, example = self._validated(state)
        provider = data_provider_of(settings)
        if provider is None:
            raise DataProviderMissing(f"{self.name} grounds on data: configure "
                                      "Settings.data_provider (CLI --data)")
        steps = self.steps(intake)
        state.context["skeleton_intake"] = intake
        state.context["skeleton_steps"] = steps
        return {"skill": self.name, "intake": "example" if example else "given",
                "tools": [tool for _, tool, _ in steps],
                "data_provider": str(getattr(provider, "name", type(provider).__name__))}

    def ground_steps(self, settings, state: RunState) -> list[GroundStep]:
        return [(name, lambda tool=tool, args=args: TOOLS[tool].call(args, settings))
                for name, tool, args in state.context.get("skeleton_steps", [])]

    def generate(self, model, settings, state: RunState) -> dict[str, Any]:
        intake = state.context.get("skeleton_intake")
        system = (f"{self.prompt}\n\n## Criteria for `{self.name}` (the rubric)\n"
                  f"{rubric.prompt_block(self.name, self.rubric_ids)}")
        user = (
            "Return JSON {summary: str, semantic_findings: [{rubric_id, severity, message, "
            "location, evidence, impact}]}. Only add findings the deterministic checks cannot "
            "settle; a check that did not run is an open gap, never a pass.\n\n"
            f"GROUNDING: {state.to_dict()['grounding']}\n\nINTAKE: "
            f"{json.dumps(intake.model_dump() if intake else {}, sort_keys=True, default=str)}")
        data = parse_json(invoke_text(model, system, user, node=Node.PLAYBOOK))
        return self.enforce(settings, state, {
            "summary": str(data.get("summary", "")),
            "semantic_findings": data.get("semantic_findings", []) or []})

    def enforce(self, settings, state: RunState, draft: Any) -> Any:
        if isinstance(draft, dict):
            draft = {**draft, "deterministic_findings":
                     [f.to_dict() for f in state.grounding_findings()]}
        return draft

    def finalize(self, settings, state: RunState) -> dict[str, str]:
        d = state.draft if isinstance(state.draft, dict) else {}
        text = report.render_for(state, f"{self.title} ({state.decision})",
                                 summary=str(d.get("summary", "")))
        rows = ["| Check | Tool | Result |", "|---|---|---|"]
        for name, tool, _ in state.context.get("skeleton_steps", []):
            res = state.grounding.get(name)
            if res is None:
                outcome = "not run"
            elif not res.ran:
                outcome = f"FAILED: {res.reason}"
            elif res.findings:
                outcome = "; ".join(f.message for f in res.findings)
            else:
                outcome = "pass"
            rows.append(f"| {name} | {tool} | {outcome.replace('|', '/')} |")
        return {f"{self.name}.md": text.rstrip("\n") + "\n\n## Checks\n\n" + "\n".join(rows)
                + "\n"}


class DataValidationSkill(DataSkeletonSkill):
    name = "data_validation"
    title = "Data validation"
    intake_model = DataValidationIntake
    rubric_ids = ("data_check_failed", "unverifiable_no_access", "conclusion_beyond_evidence")
    prompt = ("You review the result of declared data checks on one table. Report what the "
              "checks measured; never conclude a check passed when it did not run.")

    def steps(self, intake: DataValidationIntake) -> list[tuple[str, str, dict[str, Any]]]:
        out = []
        for i, check in enumerate(intake.checks, 1):
            args: dict[str, Any] = {"table": intake.table}
            if check.kind != "row_count":
                if check.column is None:
                    raise ValueError(f"the intake of {self.name} is invalid: checks.{i - 1}."
                                     f"column: a {check.kind} check needs a column")
                args["column"] = check.column
            if check.kind == "row_count":
                args["min_rows"] = 1 if check.min_rows is None else check.min_rows
            elif check.kind == "range":
                if check.min is None and check.max is None:
                    raise ValueError(f"the intake of {self.name} is invalid: checks.{i - 1}: "
                                     "a range check needs min, max or both")
                args |= {k: v for k, v in (("min", check.min), ("max", check.max))
                         if v is not None}
            elif check.kind == "freshness" and check.max_age_hours is not None:
                args["max_age_hours"] = check.max_age_hours
            out.append((f"check_{i:02d}_{check.kind}", _CHECK_TOOL[check.kind], args))
        return out


class ProductionHealthSkill(DataSkeletonSkill):
    name = "production_health"
    title = "Production health"
    intake_model = ProductionHealthIntake
    rubric_ids = ("job_run_failures", "unverifiable_no_access", "conclusion_beyond_evidence")
    prompt = ("You review the recent runs of production jobs: failures and runs far slower "
              "than the job's median. Name the job and the run ids.")

    def steps(self, intake: ProductionHealthIntake) -> list[tuple[str, str, dict[str, Any]]]:
        args = {"table": intake.table, "max_failure_rate": intake.max_failure_rate,
                "duration_factor": intake.duration_factor}
        if intake.job:
            args["job"] = intake.job
        return [("job_runs", "job_runs_health", args),
                ("job_runs_rows", "data_row_count", {"table": intake.table, "min_rows": 1})]


class CostReviewSkill(DataSkeletonSkill):
    name = "cost_review"
    title = "Cost review"
    intake_model = CostReviewIntake
    rubric_ids = ("cost_threshold_exceeded", "unverifiable_no_access",
                  "conclusion_beyond_evidence")
    prompt = ("You review daily cost per resource: the latest day against the median of the "
              "previous days. Name the resource, the day and both values.")

    def steps(self, intake: CostReviewIntake) -> list[tuple[str, str, dict[str, Any]]]:
        return [("cost_by_resource", "cost_by_resource",
                 {"table": intake.table, "threshold": intake.threshold,
                  "window_days": intake.window_days})]


SKELETONS: tuple[type[DataSkeletonSkill], ...] = (DataValidationSkill, ProductionHealthSkill,
                                                  CostReviewSkill)

__all__ = ["SKELETONS", "SKELETON_ORIGIN", "CostReviewSkill", "DataSkeletonSkill",
           "DataValidationSkill", "ProductionHealthSkill"]
