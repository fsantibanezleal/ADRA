"""experiment skill (improvement I-21).

Produces a hypothesis-driven validation experiment: a hypothesis table (probability,
impact, probe), standalone probes and a synthesis, proposed as a :class:`PageSet`.

- **Plan**: the skill resolves the run's DataProvider (``Settings.data_provider``; an
  experiment whose probes all carry a captured ``fixture`` replays them through
  :class:`ReplayData`). Without one the run stops here, before grounding, with
  :class:`DataProviderMissing` naming the setting. The model then proposes probe specs from
  the question and the provider's schema (node ``probe_plan``); they join the intake's
  probes (origin ``model``).
- **Ground**: every probe runs only through ``DataProvider.run_sql`` (one ``probe_<id>``
  step each, tool ``data_probe``). A failed probe is recorded with its reason, never as
  zero rows; a statement that is not read-only is refused before it reaches the provider.
- **Generate**: hypotheses are written after the probes, from their results; a failed
  probe reaches the model marked ``FAILED`` with its reason.
- **Finalize**: the page set ``<date>-<slug>``: the parent page, the version page
  ``v<NN>.md``, the synthesis and one CSV asset per probe that ran. The run never
  publishes it (``adra.publish``).
"""

from __future__ import annotations

import csv
import io
import json
import re
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from adra.config import Settings
from adra.connectors.base import DataProviderMissing
from adra.llm import invoke_text
from adra.nodes import Node
from adra.skills.base import GroundStep, Skill, load_prompt
from adra.state import RunState, ToolResult
from adra.tools.probe_tools import ProbeSpec, ReplayData, run_probe
from adra.utils import parse_json

_SLUG = re.compile(r"[^A-Za-z0-9]+")
_MAX_SCHEMA_CHARS = 8000
_SAMPLE_ROWS = 5

PROBE_PLAN_SYSTEM = (
    "You plan the probes of a validation experiment. Each probe is ONE read-only SQL "
    "statement (SELECT or WITH) against the tables listed in the schema, with a short "
    "purpose. Propose only probes that test the question; never a write statement.")


def _slug(text: str) -> str:
    return _SLUG.sub("-", text).strip("-").lower() or "experiment"


def _specs(raw: Any, *, origin: str, prefix: str, taken: set[str]) -> list[ProbeSpec]:
    """Probe specs from a list of dicts; a missing or taken id gets ``<prefix>NN``."""
    out: list[ProbeSpec] = []
    for i, item in enumerate(raw or [], 1):
        if not isinstance(item, dict):
            raise TypeError(f"{origin} probe {i} must be an object with sql, got {item!r}")
        pid = str(item.get("id") or "")
        if not pid or pid in taken:
            n = i
            while f"{prefix}{n:02d}" in taken:
                n += 1
            pid = f"{prefix}{n:02d}"
        try:
            spec = ProbeSpec(**{**item, "id": pid, "origin": origin})
        except ValidationError as exc:
            raise ValueError(f"{origin} probe {pid}: {exc.errors()[0]['msg']}") from exc
        taken.add(spec.id)
        out.append(spec)
    return out


def _resolve_provider(settings: Settings, probes: list[ProbeSpec]) -> Any:
    from adra.connectors import data_provider_of

    provider = data_provider_of(settings)
    if provider is not None:
        return provider
    if probes and all(p.fixture is not None for p in probes):
        return ReplayData({p.sql: p.fixture for p in probes})
    raise DataProviderMissing(
        "experiment grounds on data: configure Settings.data_provider (CLI --data), or give "
        "every probe a captured fixture to replay")


def _schema(provider: Any) -> str:
    describe = getattr(provider, "describe", None)
    if describe is None:
        return "(the provider publishes no schema)"
    try:
        text = json.dumps(describe(), sort_keys=True, default=str)
    except Exception as exc:  # noqa: BLE001 - the planner is told why it has no schema
        return f"(schema unavailable: {type(exc).__name__}: {exc})"
    return text[:_MAX_SCHEMA_CHARS]


def probe_line(spec: ProbeSpec, res: ToolResult | None) -> str:
    """One probe's result as the model and the pages read it."""
    head = f"{spec.id} ({spec.origin}) {spec.purpose or spec.sql}"
    if res is None:
        return f"{head}: NOT RUN"
    if not res.ran:
        return f"{head}: FAILED: {res.reason}"
    cols = res.data.get("columns", [])
    rows = res.data.get("rows", [])
    return (f"{head}: ran, {len(rows)} row(s), columns {cols}, "
            f"first rows {rows[:_SAMPLE_ROWS]}")


def _csv(columns: list[Any], rows: list[list[Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(columns)
    writer.writerows(rows)
    return buf.getvalue()


class ExperimentSkill(Skill):
    name = "experiment"

    def plan(self, model, settings, state):
        taken: set[str] = set()
        probes = _specs(state.intake.get("probes"), origin="intake", prefix="p", taken=taken)
        provider = _resolve_provider(settings, probes)
        planned = 0
        if not isinstance(provider, ReplayData):
            system = load_prompt("probe_plan") or PROBE_PLAN_SYSTEM
            user = (
                "Return JSON {\"probes\": [{\"id\", \"sql\", \"purpose\"}]} with the probes "
                "the question still needs (an empty list when the given probes suffice).\n\n"
                f"QUESTION: {state.intake.get('question', '')}\n"
                f"SCHEMA (table: columns): {_schema(provider)}\n"
                f"GIVEN PROBES: {[{'id': p.id, 'sql': p.sql} for p in probes]}")
            data = parse_json(invoke_text(model, system, user, node=Node.PROBE_PLAN))
            proposed = data.get("probes", []) if isinstance(data, dict) else []
            extra = _specs([p for p in proposed if isinstance(p, dict)], origin="model",
                           prefix="m", taken=taken)
            probes.extend(extra)
            planned = len(extra)
        state.context["data_provider"] = provider
        state.context["probes"] = probes
        return {"skill": self.name, "tools": ["data_probe"],
                "data_provider": str(getattr(provider, "name", type(provider).__name__)),
                "probes": [p.id for p in probes], "model_probes": planned}

    def ground_steps(self, settings: Settings, state: RunState) -> list[GroundStep]:
        provider = state.context.get("data_provider")
        return [(f"probe_{spec.id}", lambda spec=spec: run_probe(provider, spec))
                for spec in state.context.get("probes", [])]

    def _results(self, state: RunState) -> list[tuple[ProbeSpec, ToolResult | None]]:
        return [(spec, state.grounding.get(f"probe_{spec.id}"))
                for spec in state.context.get("probes", [])]

    def generate(self, model, settings, state) -> dict[str, Any]:
        system = load_prompt("experiment") or "You design validation experiments."
        intake = {k: v for k, v in state.intake.items() if k != "probes"}
        lines = "\n".join(f"- {probe_line(s, r)}" for s, r in self._results(state))
        user = (
            "Write the experiment from the probe results below. Return JSON {title, "
            "hypotheses: [{id, hypothesis, probability, impact, probe}], design, synthesis}. "
            "Conclude only what the rows of probes that ran support. A probe marked FAILED "
            "returned no evidence (it is not zero rows): name it as an open gap.\n\n"
            f"INTAKE: {intake}\nPROBE_RESULTS:\n{lines}")
        return parse_json(invoke_text(model, system, user, node=Node.EXPERIMENT))

    def finalize(self, settings, state: RunState) -> dict[str, str]:
        from adra.publish import Asset, Page, PageSet

        d = state.draft if isinstance(state.draft, dict) else {}
        slug = _slug(str(state.intake.get("slug") or "experiment"))
        date = str(state.intake.get("date") or datetime.now(UTC).date().isoformat())
        root = f"{_slug(date)}-{slug}"
        version = f"v{int(state.intake.get('version') or 1):02d}"
        title = str(d.get("title") or slug)
        results = self._results(state)

        assets: list[Asset] = []
        probe_rows = ["| Probe | Origin | Purpose | Result |", "|---|---|---|---|"]
        details: list[str] = []
        for spec, res in results:
            if res is not None and res.ran:
                name = f"{root}-{version}-{spec.id}.csv"
                assets.append(Asset(name=name, title=f"probe {spec.id}", media_type="text/csv",
                                    content=_csv(res.data.get("columns", []),
                                                 res.data.get("rows", []))))
                outcome = f"ran: {res.data.get('row_count', 0)} row(s); asset `{name}`"
            elif res is not None:
                outcome = f"FAILED: {res.reason}"  # the reason starts with the failure kind
            else:
                outcome = "NOT RUN"
            probe_rows.append(f"| {spec.id} | {spec.origin} | {spec.purpose} | {outcome} |")
            details.append(f"### {spec.id}\n\n```sql\n{spec.sql}\n```\n\n{outcome}\n")

        hyp = ["| # | Hypothesis | Probability | Impact | Probe |", "|---|---|---|---|---|"]
        for h in d.get("hypotheses", []) or []:
            if isinstance(h, dict):
                hyp.append(f"| {h.get('id')} | {h.get('hypothesis')} | {h.get('probability')} "
                           f"| {h.get('impact')} | {h.get('probe')} |")
        provider = state.plan.get("data_provider", "") if isinstance(state.plan, dict) else ""
        ran = sum(1 for _, r in results if r is not None and r.ran)
        failed = len(results) - ran

        version_page = Page(path=f"{root}/{version}.md", title=f"{title} {version}",
                            kind="version", content=(
            f"# {title} {version}\n\n> Experiment ({state.decision}); data provider "
            f"`{provider}`.\n\n## Question\n\n{state.intake.get('question', '')}\n\n"
            "## Hypotheses\n\n" + "\n".join(hyp) + f"\n\n## Design\n\n{d.get('design', '')}\n\n"
            "## Probes\n\n" + "\n".join(probe_rows) + "\n\n" + "\n".join(details)))
        synthesis = Page(path=f"{root}/synthesis.md", title=f"{title} synthesis",
                         kind="synthesis", content=(
            f"# {title}: synthesis\n\n{d.get('synthesis', '')}\n\n## Evidence\n\n"
            f"- {len(results)} probe(s) in {version}: {ran} ran, {failed} failed "
            "(a failed probe is an evidence gap, never zero rows)\n"
            + "".join(f"- {probe_line(s, r)}\n" for s, r in results)))
        parent = Page(path=f"{root}.md", title=title, kind="parent", content=(
            f"# {title}\n\n## Question\n\n{state.intake.get('question', '')}\n\n"
            f"## Pages\n\n- `{version_page.path}`: the probes and hypotheses of {version}\n"
            f"- `{synthesis.path}`: the synthesis\n"))
        state.page_set = PageSet(root=root, title=title, parent=parent,
                                 versions=[version_page], synthesis=synthesis, assets=assets)
        return {p.path: p.content for p in state.page_set.pages()}
