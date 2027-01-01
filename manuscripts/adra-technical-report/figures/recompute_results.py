"""Recompute the committed context results with the published package and compare them.

Runs ``adra.context.evaluate.evaluate`` with the default arms on the bundled synthetic corpus
(no provider key: every model-backed arm is reported as not run, as in the committed run)
and compares every value of the recomputed results document with
``docs/results/context/synthetic-1.1.0.json``. Writes ``figures/data/recompute.json``: the
package versions, the number of values compared and equal, the paths of the values that
differ, and the headline values side by side. Wall time, timings and package versions are
left out of the comparison and of the output, so a re-run writes the same bytes.

Usage::

    python figures/recompute_results.py

``ADRA_CONTEXT_MODEL_CACHE`` names the folder of the embedding model; ``HF_HUB_OFFLINE=1``
keeps the model load offline. The run takes about five minutes on a laptop CPU.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import DATA, results, write_json  # noqa: E402
from compute_artifacts import environment  # noqa: E402

for _name in list(os.environ):
    if _name.endswith("_API_KEY"):
        del os.environ[_name]

SKIPPED = ("run_info",)
TOLERANCE = 1e-9


def leaves(value: Any, path: str = "") -> Iterator[tuple[str, Any]]:
    if isinstance(value, dict):
        for key in sorted(value):
            if not path and key in SKIPPED:
                continue
            yield from leaves(value[key], f"{path}/{key}")
    elif isinstance(value, list):
        for i, item in enumerate(value):
            yield from leaves(item, f"{path}[{i}]")
    else:
        yield path, value


def same(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= TOLERANCE
    return a == b


HEADLINE = (
    ("recall@4000, hybrid+scope (test)", ("metrics", "test", "hybrid+scope", "recall@4000", "mean")),
    ("recall@4000, hybrid (test)", ("metrics", "test", "hybrid", "recall@4000", "mean")),
    ("recall@4000, scope table (test)", ("metrics", "test", "scope_table", "recall@4000", "mean")),
    ("recall@4000, static set (test)", ("metrics", "test", "static_set", "recall@4000", "mean")),
)


def dig(doc: Any, keys: tuple) -> Any:
    for k in keys:
        doc = doc[k]
    return doc


def headline(doc: dict) -> list[dict]:
    rows = [{"name": name, "value": dig(doc, keys)} for name, keys in HEADLINE]
    arm = next(a for a in doc["conformal"]["arms"] if a["name"] == "conformal_a0.10")
    rows.append({"name": "conformal recall at alpha 0.10 (test)",
                 "value": arm["metrics"]["test"]["recall"]["mean"]})
    rows.append({"name": "conformal threshold at alpha 0.10",
                 "value": arm["threshold"]["lambda_hat"]})
    for m in doc["conformal"]["matched"]:
        if m["a"] == "conformal_a0.10" and m["subset"] == "test":
            rows.append({"name": f"matched difference against {m['b']}", "value": m["diff"]})
    gate = {a["name"]: a for a in doc["gate"]["arms"]}
    for name in ("plan_gate", "agentspec_runtime", "ungated"):
        rows.append({"name": f"violations per task, {name}",
                     "value": gate[name]["metrics"]["violations_per_task"]["mean"]})
    rows.append({"name": "false-block rate, plan_gate",
                 "value": gate["plan_gate"]["metrics"]["false_block_rate"]["mean"]})
    for c in doc["criteria"]:
        rows.append({"name": f"criterion status: {c['name']}", "value": c["status"]})
    return rows


def main() -> int:
    from adra.context.corpus import load_corpus
    from adra.context.evaluate import default_arms, evaluate, resolve_arms
    from adra.context.plan_gate.scenarios import load_scenarios
    from adra.context.settings import load_context_settings

    settings = load_context_settings()
    names = resolve_arms(list(default_arms(settings)))
    corpus = load_corpus()

    def progress(done: int, total: int) -> None:
        if done % 100 == 0 or done == total:
            print(f"  {done}/{total} tasks", flush=True)

    fresh = evaluate(corpus, names, settings, name="synthetic-1.1.0", progress=progress,
                     scenarios=load_scenarios())
    committed = results()
    a = dict(leaves(committed))
    b = dict(leaves(fresh))
    paths = sorted(set(a) | set(b))
    differ = [p for p in paths if p not in a or p not in b or not same(a[p], b[p])]
    rows = []
    for c, f in zip(headline(committed), headline(fresh), strict=True):
        rows.append({"name": c["name"], "committed": c["value"], "recomputed": f["value"]})
    out = {
        "versions": environment(),
        "arms": names,
        "model_components_ran": fresh["llm_components"]["ran"],
        "compared": len(paths),
        "equal": len(paths) - len(differ),
        "differ": differ[:50],
        "differ_count": len(differ),
        "tolerance": TOLERANCE,
        "skipped": list(SKIPPED),
        "headline": rows,
    }
    write_json(DATA / "recompute.json", out)
    print(f"compared {out['compared']} values, {out['equal']} equal, {len(differ)} differ")
    for p in differ[:20]:
        print("  differs:", p, a.get(p), b.get(p))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
