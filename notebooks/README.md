# ADRA notebooks · Notebooks de ADRA

**English.** Ten worked lessons on ADRA, the same notebooks in English (`en/`) and Spanish (`es/`), under the same paths. Each one asks one question and answers it by running ADRA's methods through the published package (`adra[context]==0.8.0`) on ADRA's public data: the offline emulator, the packaged rule corpus and the plan-gate scenarios. Index: [English](en/README.md).

**Español.** Diez lecciones resueltas sobre ADRA, los mismos notebooks en inglés (`en/`) y en español (`es/`), en las mismas rutas. Cada una hace una pregunta y la responde ejecutando los métodos de ADRA con el paquete publicado (`adra[context]==0.8.0`) sobre los datos públicos de ADRA: el emulador sin conexión, el corpus de reglas empaquetado y los escenarios del control con plan previo. Índice: [español](es/README.md).

| Topic · Tema | Level 1 · Nivel 1 | Level 2 · Nivel 2 | Level 3 · Nivel 3 | Level 4 · Nivel 4 |
|---|---|---|---|---|
| `01-getting-started` | `01-first-review-run` | `02-review-loop-and-run-record` | none · ninguno | none · ninguno |
| `02-rule-selection` | `01-rules-in-scope` | `02-scope-decision-table` | `03-hybrid-retrieval-compared` | `04-conformal-selection` |
| `03-plan-gate` | `01-plans-and-orders` | `02-predicates-and-conformance` | `03-runtime-rules-and-verifiers-compared` | `04-plan-gate-measured` |

The language indexes give the reason for the missing level 3. · Los índices de cada idioma dan el motivo del nivel 3 ausente.

## Environment · Entorno

```bash
scripts/setup.sh --notebooks            # Linux, macOS; --notebooks-venv PATH places the venv elsewhere
scripts/setup.ps1 -Notebooks            # Windows; -NotebooksVenv PATH places the venv elsewhere
python scripts/run_notebooks.py         # every notebook, top to bottom, in a fresh kernel
python scripts/run_notebooks.py --only notebooks/en/02-rule-selection/04-conformal-selection.ipynb
python scripts/check_notebooks.py       # the static gates
```

`requirements.txt` pins every package exactly. The setup scripts build the notebook environment as its own virtual environment, linked from the repository as `.venv-notebooks` (ignored by git); `run_notebooks.py` runs inside it. Two notebooks of `02-rule-selection` rank rules with a dense multilingual model that is downloaded on first use (about 1 GB), into `ADRA_CONTEXT_MODEL_CACHE` when that variable is set; they run for a few minutes each.

`requirements.txt` fija cada paquete con su versión exacta. Los scripts de preparación construyen el entorno de los notebooks como un entorno virtual propio, enlazado desde el repositorio como `.venv-notebooks` (ignorado por git); `run_notebooks.py` se ejecuta dentro de él. Dos notebooks de `02-rule-selection` ordenan reglas con un modelo denso multilingüe que se descarga en el primer uso (cerca de 1 GB), en `ADRA_CONTEXT_MODEL_CACHE` cuando esa variable está definida; cada uno tarda unos minutos.

`coverage.json` maps the methods, the contracts under `docs/contracts/`, the stages of a review run and the `adra` package to the notebooks that teach them. · `coverage.json` asocia los métodos, los contratos de `docs/contracts/`, las etapas de una ejecución de revisión y el paquete `adra` con los notebooks que los enseñan.
