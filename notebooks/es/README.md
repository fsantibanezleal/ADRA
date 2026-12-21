# Notebooks de ADRA (español)

Diez lecciones resueltas, una pregunta cada una. Cada notebook ejecuta los métodos de ADRA con el paquete publicado (`adra[context]==0.8.0`) sobre los datos públicos de ADRA y lee sus propias figuras y números. El árbol en inglés (`../en/`) tiene los mismos notebooks en las mismas rutas.

Niveles: 1 es un primer contacto con una parte de la herramienta; 2 ejecuta un método paso a paso; 3 pone un método frente a sus alternativas con los mismos datos; 4 mide el método propio de ADRA contra su criterio de aceptación.

| Tema | Nivel 1 | Nivel 2 | Nivel 3 | Nivel 4 |
|---|---|---|---|---|
| `01-getting-started` | [`01-first-review-run`](01-getting-started/01-first-review-run.ipynb) | [`02-review-loop-and-run-record`](01-getting-started/02-review-loop-and-run-record.ipynb) | Sin nivel 3: el ciclo de revisión no tiene una implementación de referencia publicada que corra sin conexión sobre el emulador, y su línea de investigación necesita un modelo de chat para compararse | ninguno |
| `02-rule-selection` | [`01-rules-in-scope`](02-rule-selection/01-rules-in-scope.ipynb) | [`02-scope-decision-table`](02-rule-selection/02-scope-decision-table.ipynb) | [`03-hybrid-retrieval-compared`](02-rule-selection/03-hybrid-retrieval-compared.ipynb) | [`04-conformal-selection`](02-rule-selection/04-conformal-selection.ipynb) |
| `03-plan-gate` | [`01-plans-and-orders`](03-plan-gate/01-plans-and-orders.ipynb) | [`02-predicates-and-conformance`](03-plan-gate/02-predicates-and-conformance.ipynb) | [`03-runtime-rules-and-verifiers-compared`](03-plan-gate/03-runtime-rules-and-verifiers-compared.ipynb) | [`04-plan-gate-measured`](03-plan-gate/04-plan-gate-measured.ipynb) |

## Qué responde cada notebook

| Notebook | Pregunta |
|---|---|
| `01-getting-started/01-first-review-run` | ¿Qué hace ADRA con un pull request cuando se ejecuta sin conexión, y qué deja cada ejecución para quien la lea después? |
| `01-getting-started/02-review-loop-and-run-record` | ¿Cómo acerca cada etapa de una ejecución de revisión un pull request a una decisión, y cómo puede quien lea el registro demostrar después que nadie lo cambió? |
| `02-rule-selection/01-rules-in-scope` | ¿Qué reglas del libro de reglas de un equipo aplican a una tarea de ingeniería, y cuánto le costaría a un agente cargar el libro completo en lugar de elegir? |
| `02-rule-selection/02-scope-decision-table` | ¿Cómo convierte la tabla de decisión de alcance los campos de alcance de una tarea en un conjunto obligatorio y una lista ordenada, y qué pasa cuando el presupuesto o la consulta no alcanzan? |
| `02-rule-selection/03-hybrid-retrieval-compared` | ¿Ordenar las reglas por el texto de la tarea, con BM25, embeddings densos y fusión recíproca de rankings sobre la capa de alcance, encuentra las reglas que la tabla de alcance omite, y con qué costo en tokens? |
| `02-rule-selection/04-conformal-selection` | ¿Qué tan hondo debe llegar la selección para omitir como máximo una fracción elegida de las reglas aplicables de una tarea, y qué entrega ADRA cuando ese conjunto no cabe en el presupuesto? |
| `03-plan-gate/01-plans-and-orders` | ¿Qué necesita el plan de un agente para ser aprobado antes de su primera llamada a una herramienta, y cuáles de sus pasos rechaza el control? |
| `03-plan-gate/02-predicates-and-conformance` | Cuando un paso o una llamada deja parte de su objetivo sin declarar, ¿cómo decide el control si aplica una regla compilada, y qué llamadas de un plan aprobado sigue rechazando la ejecución? |
| `03-plan-gate/03-runtime-rules-and-verifiers-compared` | En los 360 escenarios de ADRA, ¿cómo detectan infracciones de reglas las comprobaciones por llamada publicadas (reglas en tiempo de ejecución y un verificador con modelo) y una revisión después del trabajo, y qué rechaza cada una a cambio? |
| `03-plan-gate/04-plan-gate-measured` | En los 360 escenarios de ADRA, ¿cuántas infracciones de reglas evita controlar el plan antes de la primera llamada frente a revisar cada llamada con reglas en tiempo de ejecución, y cuánto trabajo conforme rechaza a cambio? |

## Cómo ejecutarlos

Construye el entorno de los notebooks con `scripts/setup.ps1 -Notebooks` (Windows) o `scripts/setup.sh --notebooks` (Linux, macOS) y luego ejecuta `python scripts/run_notebooks.py` desde la raíz del repositorio: cada notebook se ejecuta de principio a fin en un kernel nuevo. `python scripts/check_notebooks.py` ejecuta las revisiones estáticas. Los notebooks que ordenan reglas con el modelo denso lo descargan (cerca de 1 GB) en el primer uso, en la carpeta que nombra `ADRA_CONTEXT_MODEL_CACHE` cuando está definida.
