# 06 · Scope decision table with pinned rules

The first step of context assembly (`adra/context`): before any ranking, decide from the
task's scope which rules certainly apply and which certainly do not. Every rule unit is one
row of a decision table over five scope dimensions; the pinned rows that hold form the
**mandatory set** M, which is always selected, whatever the budget. If M alone does not fit
the budget, the selection **fails closed**: it reports the shortfall and never drops a
pinned rule.

Read order: 05, **06**, 07, 08. Landing: [methodologies.md](./methodologies.md). Code:
`adra/context/scope.py` (the table), `adra/context/selection.py` (`fill_budget`).

## The table

A **rule unit** $r$ (contract `adra-context` 1.0.0, `RuleUnit`) carries a scope
$S_r = (S_r^{d})_{d \in D}$ over the dimensions

$$D = \{\text{workspaces},\ \text{repositories},\ \text{task\_types},\ \text{environments},\ \text{action\_classes}\},$$

where each $S_r^{d}$ is a set of allowed values; an empty set means "any" (`-` in
decision-table notation). Repositories are glob patterns, the other dimensions exact values,
and action classes come from a fixed vocabulary
$A = \{\text{read}, \text{write}, \text{deploy}, \text{promote}, \text{comment}, \text{message}\}$.
A unit is **pinned** when it is a hard rule (`pinned: true`).

A **query** $q$ (`ContextQuery`) states the task text, a token budget $B$ and, when known, a
workspace, a repository, a task type, an environment and the action classes the task may
take. A field left empty is unknown, written $q_d = \bot$.

Each entry of row $r$ is evaluated against $q$ with three outcomes:

$$
e_d(r, q) =
\begin{cases}
\text{holds} & \text{if } S_r^{d} = \varnothing,\\
\text{unknown} & \text{if } S_r^{d} \neq \varnothing \text{ and } q_d = \bot,\\
\text{holds} & \text{if } \mathrm{match}_d(q_d, S_r^{d}),\\
\text{fails} & \text{otherwise,}
\end{cases}
$$

with $\mathrm{match}_d(v, S) = [\exists p \in S: \mathrm{fnmatchcase}(v, p)]$ for
repositories, $[q_{\text{action\_classes}} \cap S \neq \varnothing]$ for action classes,
and $[v \in S]$ for the other dimensions. The row's outcome is

$$
\mathrm{status}(r, q) =
\begin{cases}
\text{fails} & \text{if } \exists d: e_d(r, q) = \text{fails},\\
\text{unknown} & \text{else if } \exists d: e_d(r, q) = \text{unknown},\\
\text{holds} & \text{otherwise.}
\end{cases}
$$

The **hit policy is collect** (OMG Decision Model and Notation, https://www.omg.org/spec/DMN/;
"the decision table result contains the output of all satisfied rules", Camunda's
description of the policy, https://docs.camunda.io/docs/components/modeler/dmn/decision-table-hit-policy/):
every holding row is returned and none is chosen over another. The table is **complete**:
every query, with or without scope fields, gets an answer, and every row lands in exactly
one of the three outcomes.

The **mandatory set** is

$$M(q) = \{\, r : \mathrm{pinned}(r) \wedge \mathrm{status}(r, q) = \text{holds} \,\},$$

ordered by specificity $\sigma(r) = |\{d : S_r^{d} \neq \varnothing\}|$, most specific first,
then by rule id. Unknown is never enough for M: a query with no scope fields gets only the
unscoped pinned rules.

## Budget and the fail-closed path

Let $t(r)$ be the tokens of unit $r$ under the recorded estimator (ADR-0012; offline default
$t(r) = \lceil |\mathrm{render}(r)| / 4 \rceil$) and $T(M) = \sum_{r \in M} t(r)$.

- If $T(M) > B$, the selection has status `fail_closed`: it holds all of M and nothing else,
  and its reason states the shortfall $T(M) - B$. `python -m adra context select` exits 2.
- Otherwise M is selected first, then the ranked candidates $c_1, c_2, \ldots$ of the method
  in order: $c_i$ is selected whole when $T(M) + \sum_{j<i,\ c_j \text{ selected}} t(c_j) + t(c_i) \le B$,
  and listed as dropped otherwise; the walk goes on, so a later, shorter unit can still fit.
  A unit is never cut in half.

## Two uses

- **As the mandatory layer** (`MethodSpec.scope_layer = true`, the `+scope` arms of the
  harness) under any ranking method: M goes first, and the units whose scope fails are
  removed before the method ranks the rest. Rows that are unknown stay in the pool: the
  method may still find them.
- **Alone** (`scope_table`): after M, the non-pinned rows that hold with at least one
  restricted dimension (rows scoped to this query), by specificity then id. An unscoped
  non-pinned row says nothing about the query and is not collected.

Every selection records, for each mandatory unit, the dimensions that matched (for example
`pinned; scope holds: environments, action_classes`).

## Parameters

| Parameter | Where | Default | Meaning |
|---|---|---|---|
| $B$ | `ContextQuery.budget_tokens` | none (required) | the token budget of the selection |
| estimator | `ContextSettings.estimator` | `chars_per_token_4` | how $t(r)$ is counted (ADR-0012) |
| `scope_layer` | `MethodSpec` | `true` | the table as the mandatory layer under a ranking method |
| `k` | `MethodSpec` | none | at most k ranked units after M (none: the budget alone decides) |

## Failure modes

- **Missing scope fields.** A pinned rule restricted to `prod` is not in M when the query
  leaves the environment empty. The layer is only as complete as the query: fill every field
  the caller knows. The evaluation measures this with the `scope_hidden` tag.
- **Wrong or missing scope metadata on a rule.** A rule scoped too narrowly is removed from
  the pool for queries it should cover; one scoped too broadly floods every selection. The
  table applies the metadata; it cannot check it.
- **A pinned set larger than the budget.** The selection fails closed by design. The remedy
  is upstream: split the task (narrower scope gives a smaller M), shorten the pinned units,
  or raise the budget; never drop a pinned rule.
- **Vocabulary drift.** Exact values must be spelled as the corpus spells them (`prod`
  versus `production`). The action-class vocabulary is fixed by the contract.
- **Scope is not applicability.** A non-pinned rule whose scope holds may still be about
  another situation; the table alone ranks it by specificity, not by the task text. That is
  what the ranking methods on page 07 are for.

## How to use it on your own corpus

1. Write one `RuleUnit` per line to `rules.jsonl` (schema:
   `docs/contracts/adra-context.schema.json`, `$defs/RuleUnit`; examples under
   `docs/contracts/examples/context/`). Give each rule the narrowest scope that is true and
   mark hard rules `pinned`.
2. Select with the table as the mandatory layer:

   ```
   python -m adra context select --corpus path/to/folder --method bm25+scope \
       --query '{"task": "promote the billing fix", "environment": "prod", "action_classes": ["promote"], "budget_tokens": 4000}'
   ```

3. Treat exit code 2 as a stop: the pinned rules do not fit; narrow the task or raise the
   budget.
4. To measure it, add `tasks.jsonl` (one `ContextTask` with its applicable rules per line)
   and a manifest, and run the protocol of page 08.

## Results on the synthetic corpus

The committed run is `docs/results/context/synthetic-1.0.0.md` (generated from its JSON by
the harness; arms `scope_table`, `static_set+scope`, `bm25+scope`, `hybrid+scope` and the
others). By construction, every arm with the layer has pinned presence 1 on every task, and
the fail-closed share is 0 at 4,000 and 8,000 tokens because the synthetic pinned set is a
few hundred tokens; `tests/context/test_context_scope.py` covers the fail-closed path.
