# ADR-0013 · Conformal rule selection: the missed-fraction loss, the largest feasible score threshold, ties in, never a silent threshold

**Status:** Accepted

## Context
Scope-gated conformal rule selection (`adra/context/conformal.py`, issue 44; method page
09) loads the mandatory set M of the scope decision table plus every scope-gated candidate
whose base score clears a threshold $\hat\lambda$ calibrated on past tasks, so that the
expected missed fraction of the applicable rules stays under a target $\alpha$. A top-k or
budget cut has no such target: it keeps as many units as fit, whatever they cover. Several
choices decide whether the target means anything: the loss, the direction of the
threshold, ties, tasks with nothing applicable, a calibration set too small for $\alpha$,
weighting for drift, and which tasks may calibrate.

Sources:

- Angelopoulos, Bates, Fisch, Lei and Schuster, "Conformal Risk Control", ICLR 2024,
  arXiv 2208.02814: the rule of their Eq. (4),
  $\hat\lambda = \inf\{\lambda : \frac{n}{n+1}\hat R_n(\lambda) + \frac{B}{n+1} \le \alpha\}$
  ($\lambda_{\max}$ when none qualifies), for losses bounded by $B$ and non-increasing in
  $\lambda$; Theorem 1, $\mathbb{E}[L_{n+1}(\hat\lambda)] \le \alpha$ under exchangeability
  of the calibration and test losses; the false negative rate as a loss (their Eq. 18); the
  weighted rule for covariate shift (Section 4.1, Eq. 26).
- Tibshirani, Barber, Candès and Ramdas, "Conformal Prediction Under Covariate Shift",
  NeurIPS 2019, arXiv 1904.06019, and Barber, Candès, Ramdas and Tibshirani, "Conformal
  prediction beyond exchangeability", Annals of Statistics 2023, arXiv 2202.13415: weighted
  calibration, and what a weight that is not the likelihood ratio does and does not give.

## Decision
- **Loss.** For task $i$ with applicable set $A_i$ and conformal set
  $C_i(\lambda) = M_i \cup \{u : s_i(u) \ge \lambda\}$, the loss is the missed fraction
  $L_i(\lambda) = \lvert A_i \setminus C_i(\lambda) \rvert / \lvert A_i \rvert$ (their Eq.
  18), bounded by $B = 1$. Applicable units the scope layer removed, or that the base scorer
  does not rank, count as missed at every score threshold.
- **Threshold direction.** The paper's $\lambda$ grows the set; a score threshold grows the
  set as it falls. The selection sweeps the distinct calibration scores in descending order,
  starting at $+\infty$ (M alone), and takes the first, that is the **largest**, score
  threshold whose corrected risk $\frac{n}{n+1}\hat R_n + \frac{B}{n+1}$ is at most $\alpha$:
  the smallest set the rule allows. $+\infty$ is recorded as `mandatory_only`; when no score
  qualifies, $\hat\lambda$ is the paper's $\lambda_{\max}$, the full candidate pool
  (`full_set_infeasible`). With uniform or window weights the comparison runs in exact
  rational arithmetic; with recency weights in floating point with a tolerance of
  $10^{-12}$.
- **Ties.** Every candidate whose score equals $\hat\lambda$ is in the set. The set is
  ordered by score (descending), then by rule id; unscored pool members, only present in the
  full pool, come last by rule id.
- **Empty applicable set.** A task with no applicable unit has loss 0 and counts in $n$.
- **Small calibration.** When $B/(n+1) > \alpha$ no threshold can meet $\alpha$. The
  selection then returns the full candidate pool (`full_set_small_calibration`, the
  default) or, with `on_small_calibration = "refuse"`, raises `CalibrationTooSmall` naming
  the minimum $n = \lceil B/\alpha - 1 \rceil$. Never a threshold the rule did not produce.
- **Weights.** `recency` weighs a calibration task by $2^{-\mathrm{age}/h}$ (half-life $h$,
  default 90 days) and `window` keeps the tasks of the last $d$ days (default 180); the
  corrected risk becomes $(\sum_i w_i L_i + w_{\mathrm{test}} B)/(\sum_i w_i + w_{\mathrm{test}})$
  with $w_{\mathrm{test}} = 1$, the form of the weighted rule. These weights are a heuristic
  for drift, not the likelihood ratio the rule assumes: no guarantee is claimed for them.
- **Calibration source.** By default the training side of the grouped temporal split at
  the manifest's cutoff. `Calibration.check_disjoint` refuses a calibration that shares a
  task or an incident group with the test side, and the evaluation harness calls it before
  any threshold is computed.
- **Record.** Every conformal selection carries a `ConformalRecord` (contract
  `adra-context` 1.1.0): the parameters, $n$, the effective $n$, the minimum $n$,
  $\hat\lambda$, the threshold kind, the empirical and corrected risks, the calibration
  source and the base scorer.

## Consequences
- Under exchangeability of calibration and test tasks, the expected missed fraction on the
  test tasks is at most $\alpha$ (Theorem 1): held-out recall of at least $1 - \alpha$ in
  expectation, on the corpus the calibration came from. It is a marginal statement over
  tasks, not a bound for each task, and not a statement about another corpus: recall on the
  synthetic corpus is not recall on a real one.
- The lower bound of the paper (their Theorem 2) needs continuous losses without jumps; the
  missed fraction has jumps, so only the upper bound is claimed.
- A weak base scorer that leaves applicable units unranked makes every score threshold
  infeasible at a small $\alpha$, and the selection becomes the full pool: correct, and
  expensive. The record says so (`full_set_infeasible`).
- The set is not bounded by a token budget. A set that does not fit is never truncated
  (that would void the target); the budget preflight decides what is delivered (ADR-0014).
- Ties make the set larger than the threshold alone would suggest when many units share a
  score; the order is deterministic, so two runs with the same corpus, calibration and
  parameters give the same set.
