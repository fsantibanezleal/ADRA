# ADR-0016 · Plan verifier: one JSON object of cited verdicts; uncited answers rejected and recorded; unchecked never means passed

**Status:** Accepted

## Context
Some rules cannot be compiled to a predicate (ADR-0015): "a message carries only what was
ordered" depends on what the owner wrote, not on a field of the step. The plan-first rule
gate sends such rules to a model, the plan verifier. A model answer is the weakest evidence
the gate handles: it can name a rule that was never sent, point at a step that does not
exist, give a verdict with no anchor, or not be parseable at all. If such an answer were
trusted, a hallucinated violation would block a compliant plan, and a hallucinated
"satisfied" would pass a rule nobody checked. Without a model, the same rules must not be
reported as passed either.

Sources:

- Kang, Yu and Hwang, arXiv 2606.29225 (PolicyGuard): a verifier of agent actions against
  written policies that returns remediation messages tied to the rule and the action.
- ADR-0003: every model call goes through ADRA's own chat model seam.

## Decision
- **Seam.** The verifier calls `adra.llm.invoke_text` with node `critic`; the command line
  and the evaluation harness resolve its model from the catalog's `critic` role. No other
  path calls a model, and no environment variable is read during a run.
- **Input.** The rule statements (id and text), the owner's messages and the typed steps
  with their authorizations, rendered by `render_plan`.
- **Output schema.** One JSON object, and nothing else:
  `{"verdicts": [{"rule_id", "verdict", "step_ids", "reason", "remediation"}]}`, with
  `verdict` one of `violated`, `satisfied` or `not_applicable`, and `step_ids` a non-empty
  list. A fenced block or text around the object is tolerated; the object is parsed with
  `json.loads`.
- **Rejection.** An answer that is not a JSON object with a `verdicts` list is rejected
  whole. An item is trusted only when it cites a rule id that was sent, at least one step
  id, every step id known in the plan, and one of the three verdicts; any other item is
  rejected. Every rejection is recorded on the `VerifierRecord` with the raw text (first 500
  characters) and the reason.
- **Effect of trusted verdicts.** A trusted `violated` verdict adds one violation per cited
  step, with source `verifier` and a remediation in the gate's single form: `Step <id>
  (<what it does>) breaks rule <rule id>: <statement>. <advice> Then submit the revised
  plan.` `satisfied` and `not_applicable` mark the rule as verified.
- **Unchecked rules.** A rule without a compiled check and without a trusted verdict (no
  model given, the answer rejected, or the rule not answered) is listed in
  `unchecked_rules` with the reason, never as passed. Without a model the reason is "not
  checked by a verifier: no verifier model was given". The gate's `on_unchecked` decides
  what an unchecked rule does to the decision: `allow` (default) approves the plan with the
  list attached; `block` blocks it.
- **Evaluation.** A model-backed arm without a configured model is reported as not run,
  with the reason, and the deterministic parts of the plan gate still run with their
  verifier recorded as not run and the count of rules it did not check.

## Consequences
- A verdict the gate acts on always names the rule and the steps it is about, so a person
  can check it against the plan.
- A cited but wrong verdict still blocks or passes; citation is necessary, not sufficient.
  The rejected answers and the model calls are counted in the evaluation so that a verifier
  that omits citations is visible.
- With the default `allow`, a plan can be approved while some rules were never checked;
  the decision says which, and a caller that cannot accept that sets `on_unchecked` to
  `block`.
- The verifier adds one model call per gated plan that holds an uncompiled rule; plans whose
  rules all compile never call a model.
