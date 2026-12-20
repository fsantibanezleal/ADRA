# 09 · Scope-gated conformal rule selection with a fail-closed budget preflight

A selection method of context assembly (`adra/context`, contract `adra-context` 1.1.0) that
replaces "the top k" or "whatever fits the budget" with a set whose expected missed fraction
of applicable rules is controlled. The scope decision table of page 06 gives the mandatory
set M and removes the rules whose scope fails; a base scorer (by default the hybrid ranking
of page 07) scores the rest; a threshold calibrated by conformal risk control on past,
labelled tasks decides which scored rules join M. Before anything is delivered, a budget
preflight checks that the set fits and, when it does not, never truncates it: it asks for a
split of the task, compresses rules to one statement line each, or escalates.

Read order: 06, 07, 08, **09**, 10. Landing: [methodologies.md](./methodologies.md). Code:
`adra/context/conformal.py`, `adra/context/preflight.py`, `adra/context/selection.py`
(`select` with the `conformal` method). Decisions: ADR-0013 (threshold, loss, ties, small
calibration), ADR-0014 (preflight order and statement lines).

## The set

$$
C(x) = M(x) \,\cup\, \{\, u \in P(x) : s(x, u) \ge \hat{t} \,\}
$$

- $x$: the query (task text, scope fields, action classes, budget);
- $M(x)$: the mandatory set of the scope decision table (the pinned rules whose scope holds,
  page 06);
- $P(x)$: the pool, every rule not in $M(x)$ whose scope does not fail on $x$;
- $s(x, u)$: the score the base scorer gives rule $u$ (`hybrid`: the reciprocal rank fusion
  score, or $1/\mathrm{rank}$ after listwise reranking when a reranker ran; `bm25`: the BM25
  score; `scope_table` and `static_set`: $1/\mathrm{rank}$). A rule of the pool the base did
  not rank (beyond its depth) has no score and joins only the full pool;
- $\hat{t}$: the calibrated threshold (lambda-hat in the records), or one of the two limits
  below.

Every rule whose score equals $\hat{t}$ is in the set. The set is ordered by score
(descending), then by rule id. The record of a selection names the score it read
(`conformal.score`).

## The loss

For a task $i$ with applicable set $A_i$ (ground truth),

$$
L_i(t) = \begin{cases} 1 - \dfrac{\lvert C_t(x_i) \cap A_i \rvert}{\lvert A_i \rvert} & \lvert A_i \rvert > 0 \\[4pt] 0 & A_i = \varnothing \end{cases}
$$

where $C_t$ is the set at threshold $t$. This is the false negative rate of Angelopoulos,
Bates, Fisch, Lei and Schuster, "Conformal Risk Control" (ICLR 2024, arXiv 2208.02814,
Section 3.1, Eq. 18). It is bounded by $B = 1$ and it does not increase as $t$ falls (the
set only grows). A task with no applicable rule has loss 0 and counts in $n$.

## The threshold

The paper's parameter $\lambda$ grows the set and its rule (Eq. 4) is

$$
\hat{\lambda} = \inf\left\{ \lambda : \frac{n}{n+1}\,\hat{R}_n(\lambda) + \frac{B}{n+1} \le \alpha \right\},
\qquad \hat{R}_n(\lambda) = \frac{1}{n}\sum_{i=1}^{n} L_i(\lambda),
$$

with $\hat{\lambda} = \lambda_{\max}$ (the largest set) when no $\lambda$ qualifies. Here the
set grows as the score threshold falls, so the same rule picks the **largest** threshold
whose corrected risk meets the target:

$$
\hat{t} = \max\left\{ t \in S : \frac{n}{n+1}\,\hat{R}_n(t) + \frac{B}{n+1} \le \alpha \right\},
\qquad S = \{+\infty\} \cup \{ s(x_i, u) : u \in A_i \cap P(x_i),\ i \le n \}
$$

- $n$: the calibration tasks; $\alpha \in (0, 1)$: the target risk;
- $t = +\infty$ is M alone (`mandatory_only`); the losses only change at the scores in $S$,
  so the sweep visits each distinct score once, from the highest down;
- **no feasible threshold** (no $t \in S$ qualifies, because some applicable rules lie
  outside the pool or were not ranked): the set is the full pool, the paper's
  $\lambda_{\max}$ (`full_set_infeasible`);
- **small calibration**: when $B/(n+1) > \alpha$ no threshold can qualify whatever the
  losses; the method returns the full pool (`full_set_small_calibration`) or, with
  `on_small_calibration = "refuse"`, raises an error naming the minimum
  $n = \lceil B/\alpha - 1 \rceil$ (9 at $\alpha = 0.1$). A threshold is never chosen
  silently.

Uniform and window weights are computed in exact rational arithmetic; recency weights in
floating point with a tolerance of $10^{-12}$ on the comparison with $\alpha$.

## The guarantee and its assumptions

Theorem 1 of the paper (Section 2.1, conclusion Eq. 7): if the calibration tasks and the new
task are exchangeable, each $L_i$ is non-increasing in the set and right-continuous,
$L_i(\lambda_{\max}) \le \alpha$ and $\sup L_i \le B$ (the conditions of Eq. 6), then

$$
\mathbb{E}\big[L_{n+1}(\hat{t})\big] \le \alpha ,
$$

that is, the expected recall of the applicable set on a new task is at least $1 - \alpha$.
What this does and does not give:

- It is an expectation over calibration sets and tasks, not a per-task bound: single tasks
  miss more than $\alpha$ of their rules.
- It needs exchangeability. A rule book changes over time and so does the task mix; under a
  temporal split the condition does not hold and the held-out recall is a measurement, not
  the guarantee. The harness reports it with an interval.
- It needs $L_i(\lambda_{\max}) \le \alpha$: the full pool must cover the applicable rules.
  An applicable rule removed by the scope layer (a wrong scope) is out of reach of any
  threshold; the calibration record shows the risk of the full pool when it is the only
  option (`full_set_infeasible`).
- The lower bound of Theorem 2 (Eq. 5, $\alpha - 2B/(n+1)$) needs i.i.d. data and a loss
  without jumps; this loss jumps, so the method claims no lower bound: a set can be larger
  than needed.
- The guarantee is about the labels. Rules nobody labelled as applicable are invisible to
  it.
- **Synthetic recall is not real-corpus recall.** The committed results come from the
  synthetic corpus of `adra/data/context_corpus`; they show the method works as specified
  on a controlled world, not what recall it reaches on any real rule book.

## Weighted calibration (drift)

| `weighting` | Weight $w_i$ of calibration task $i$ |
|---|---|
| `none` | $1$ |
| `recency` | $2^{-a_i / h}$, $h$ = `half_life_days` (default 90) |
| `window` | $1$ if $a_i \le W$, else $0$; $W$ = `window_days` (default 180) |

$a_i$ is the age of task $i$ in days at the reference time (default: the latest calibration
task; recorded as `reference_time`). The corrected risk becomes

$$
\frac{\sum_{i} w_i L_i(t) + w_{n+1} B}{\sum_{i} w_i + w_{n+1}} \le \alpha, \qquad w_{n+1} = 1,
$$

the form of the weighted rule for covariate shift (Section 4.1, Eq. 26 of the paper, after
Tibshirani, Barber, Candès and Ramdas, "Conformal Prediction Under Covariate Shift", NeurIPS
2019, arXiv 1904.06019). That rule's guarantee (Eq. 27, Proposition 2) needs the weights to
be the likelihood ratio between test and calibration data. Recency weights are a heuristic
for drift, not that ratio, so **no guarantee is claimed for them**; Barber, Candès, Ramdas
and Tibshirani, "Conformal prediction beyond exchangeability" (Annals of Statistics, 2023,
arXiv 2202.13415) study fixed weights without exchangeability, with a coverage loss that
depends on how far the data are from exchangeable, which nothing here measures. A window is
the uniform rule over the tasks it keeps; its $n$ is the number kept, and the small-
calibration rule applies to it.

## Calibration never sees a test task

`Calibration.check_disjoint(test_ids, test_groups)` refuses a calibration that holds a test
task or shares an incident group with the test side. The harness calls it before any
threshold is computed and records `enforced_by` with the counts (always 0) in the results.
`select` without a calibration calibrates on the corpus tasks on the training side of the
grouped temporal split at the manifest's cutoff (page 08); a calibration can be passed in to
reuse it (`calibration=`, from `adra.context.conformal.calibrate`).

## The budget preflight

The conformal set is never truncated to fit a budget: a cut set would lose the recall the
threshold was calibrated for, silently. With budget $B_{\mathrm{tok}}$, $T(\cdot)$ the
tokens of a set (ADR-0012) and $T_{\mathrm{line}}(\cdot)$ the tokens of statement lines, the
preflight takes the first outcome that applies, in this order (ADR-0014):

1. `fits`: $T(M \cup C) \le B_{\mathrm{tok}}$; the set is delivered in full text.
2. `split_required`: splitting the task along a scope dimension gives parts that each fit.
   A dimension is offered when the query takes several action classes (one part per class)
   or leaves a single-valued dimension (workspace, repository, task type, environment)
   unknown while the rules at stake name values for it (one part per value, plus `*` for any
   other). The record names every dimension tried with the tokens of each part; M alone is
   delivered.
3. `compressed`: no split fits but statement lines do: first the candidates only
   ($T(M) + T_{\mathrm{line}}(C) \le B_{\mathrm{tok}}$, M in full text), then every unit
   ($T_{\mathrm{line}}(M \cup C) \le B_{\mathrm{tok}}$). The statement line of a rule is
   `<rule id>: <title>` (`adra.context.models.STATEMENT_LINE`); the full text is looked up
   by rule id when needed.
4. `escalate`: nothing fits; M alone is delivered and the task goes to its owner with the
   numbers.

A pinned rule is never dropped: M is delivered in every outcome, in full text except in the
last stage of `compressed`. Every option's numbers are recorded on the selection
(`preflight`), and `select` returns the status `fail_closed` (exit code 2 on the command
line) for every outcome but `fits`.

## Parameters

| Parameter (`ConformalParams`) | Default | Meaning |
|---|---|---|
| `base` | `hybrid` | the base scorer: `hybrid`, `bm25`, `scope_table` or `static_set`; the retrieval parameters of the `MethodSpec` configure it |
| `alpha` | 0.1 | the target risk, $0 < \alpha < 1$ |
| `weighting` | `none` | `none`, `recency` or `window` |
| `half_life_days` | 90 | the half-life $h$ of recency weights |
| `window_days` | 180 | the window $W$ |
| `on_small_calibration` | `full_set` | `full_set` or `refuse` when $B/(n+1) > \alpha$ |

The method always runs with the scope layer (`scope_layer = true`); `k` does not apply to it.
The selection (contract `adra-context` 1.1.0) records `conformal` (alpha, base, score,
weighting, $n$, effective $n$, minimum $n$, lambda-hat, the threshold kind, corrected and
empirical risk, the loss, its bound, the tie rule, the empty-set rule and the calibration
source), `preflight` (the outcome and every number) and `compressed` (the statement lines
delivered).

## Failure modes

From the research behind the method and what the synthetic run shows:

- **A weak scorer makes the guarantee cheap and the set huge.** The threshold meets
  $\alpha$ by taking more rules; the sets then hit the preflight on most tasks at a tight
  budget. With the scope-table ranking alone, no threshold meets $\alpha = 0.1$ on the
  synthetic calibration tasks and the set is the whole pool. Read the mean tokens and the
  preflight outcomes next to the recall.
- **The scope layer carries most of the gain.** On the synthetic corpus the conformal set
  beats the hybrid ranking without the scope layer at matched mean tokens by a wide margin,
  but it does not beat the hybrid ranking with the scope layer cut at the same mean tokens:
  the threshold buys a calibrated, per-task cut and the preflight, not more recall per
  token. Both comparisons are in the results.
- **Partial, biased labels.** When labels come from corrections, they over-represent the
  misses someone noticed, and the measured recall over-states the true recall.
- **Drift.** Rules are added and tasks change; calibrate on recent tasks (window or recency
  weights) and recalibrate when the rule book changes.
- **Small calibration sets** give a loose correction ($B/(n+1)$) and large sets.
- **Label noise** in the calibration tasks moves the threshold directly.

## How to use it on your own corpus

1. Export the rules as `rules.jsonl` and label past tasks in `tasks.jsonl` with their
   applicable rules and timestamps; set `split_cutoff` in `manifest.json` (page 08). The
   tasks before the cutoff are the calibration set; keep at least $\lceil 1/\alpha - 1
   \rceil$ of them, and many more for a useful set.
2. Select:

   ```
   python -m adra context select --corpus path/to/folder --query query.json \
       --method conformal --alpha 0.1 [--base hybrid] [--weighting recency]
   ```

   Exit code 0: the set fits and is delivered. Exit code 2: the preflight split, compressed
   or escalated; read `preflight.outcome` and `preflight.reason`. Use `--base bm25` where no
   model download is possible.
3. Read `conformal.kind`: `calibrated` is the normal case; `full_set_*` means the threshold
   could not meet $\alpha$ and the whole pool was returned.
4. Measure held-out recall with `python -m adra context evaluate --corpus <folder>` before
   trusting $\alpha$ on that corpus.

## Results on the synthetic corpus

`docs/results/context/synthetic-1.1.0.md`, section "Scope-gated conformal rule selection",
holds the five conformal arms (alpha 0.05, 0.1 and 0.2, and 0.1 with recency weights and
with a window): held-out recall with its bootstrap interval and the binomial half-width,
mean tokens, preflight outcomes at 4,000 and 8,000 tokens, pinned presence, the cold-start
subset, and recall against the hybrid arms at matched mean tokens. The declared criterion is
evaluated there and printed met or not met. The file is generated from the results JSON and
never edited by hand.
