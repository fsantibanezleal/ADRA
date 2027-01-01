"""Paths, file helpers and the plot style shared by the scripts of the technical report.

The scripts run with the notebook environment of the repository (``adra[context]==0.8.0``,
matplotlib and numpy). Every figure is a vector PDF readable in grayscale: series are told
apart by line style, marker and hatch, never by colour alone.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPORT = HERE.parent
REPO = REPORT.parents[1]
DATA = HERE / "data"
GENERATED = REPORT / "generated"
RESULTS = REPO / "docs" / "results" / "context" / "synthetic-1.1.0.json"
CONTRACTS = REPO / "docs" / "contracts"
MANIFEST = REPO / "adra" / "data" / "context_corpus" / "manifest.json"

# The commit whose tree produced the committed results (the run section of
# docs/results/context/synthetic-1.1.0.md names the package metadata of an editable
# install; the code that ran is this commit).
RESULTS_COMMIT = "4604e67a1a9231be2271914d6132c5043fff05f5"


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
                    encoding="utf-8", newline="\n")


def results() -> dict[str, Any]:
    return read_json(RESULTS)


GRAYS = ("0.0", "0.35", "0.6", "0.8")
LINES = ("-", "--", ":", "-.")
MARKERS = ("o", "s", "^", "D", "v", "x", "P", "*")
HATCHES = ("", "///", "...", "xxx", "\\\\\\", "++", "ooo", "--")


def style() -> None:
    import matplotlib

    matplotlib.use("pdf")
    import matplotlib.pyplot as plt

    plt.rcParams.update({
        "font.family": "serif",
        "font.size": 9,
        "axes.titlesize": 9,
        "axes.labelsize": 9,
        "legend.fontsize": 8,
        "xtick.labelsize": 8,
        "ytick.labelsize": 8,
        "axes.grid": True,
        "grid.color": "0.85",
        "grid.linewidth": 0.5,
        "axes.edgecolor": "0.2",
        "lines.linewidth": 1.2,
        "pdf.fonttype": 42,
        "svg.hashsalt": "adra-technical-report",
        "hatch.linewidth": 0.6,
    })


def save(fig: Any, name: str) -> Path:
    """Write ``name``.pdf next to this file with fixed metadata, so a re-run gives the
    same bytes."""
    out = HERE / f"{name}.pdf"
    fig.savefig(out, format="pdf", bbox_inches="tight",
                metadata={"CreationDate": None, "ModDate": None, "Producer": None,
                          "Creator": "adra technical report figures"})
    import matplotlib.pyplot as plt

    plt.close(fig)
    return out
