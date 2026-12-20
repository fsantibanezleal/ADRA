# ADRA engine · Architecture Decision Records

These ADRs record the **engine's** architecture decisions (distinct from a *client's*
governance ADRs under `adra/clients/synthetic/<client>/adr/`). Each is grounded in the
deep-research dossier produced before the build.

| ADR | Decision |
|---|---|
| [ADR-0001](ADR-0001-deterministic-first-grounding.md) | Deterministic-first grounding: tools are ground truth |
| [ADR-0002](ADR-0002-hand-rolled-orchestrator.md) | Hand-rolled orchestrator, not an agent-framework runtime |
| [ADR-0003](ADR-0003-owned-chatmodel-seam.md) | ADRA-owned `ChatModel` seam + native-SDK providers (no LangChain) |
| [ADR-0004](ADR-0004-shared-typed-rubric.md) | One shared, typed rubric for all adversarial criteria |
| [ADR-0005](ADR-0005-blocking-critic-and-escalation.md) | Blocking critic + human escalation (never silent approval) |
| [ADR-0006](ADR-0006-immutable-provenance.md) | Immutable provenance run record |
| [ADR-0007](ADR-0007-client-agnostic-grounding.md) | Client-agnostic grounding; no client/domain in the engine |
| [ADR-0008](ADR-0008-connector-protocol-and-emulator.md) | Connector `Protocol` + offline emulator as a real backend |
| [ADR-0009](ADR-0009-two-repo-split-and-secrets.md) | Two-repo split + BYOK/vault secrets model |
| [ADR-0010](ADR-0010-bm25-through-bm25s.md) | BM25 through the `bm25s` package, Lucene variant, in the `context` extra |
| [ADR-0011](ADR-0011-local-dense-embeddings-fastembed.md) | Local dense embeddings: `fastembed` with a multilingual ONNX model |
| [ADR-0012](ADR-0012-token-estimator.md) | Token estimator: an offline character ratio by default, the provider's counter on request |
| [ADR-0013](ADR-0013-conformal-rule-selection-threshold.md) | Conformal rule selection: the missed-fraction loss, the largest feasible score threshold, ties in, never a silent threshold |
| [ADR-0014](ADR-0014-budget-preflight-order.md) | Budget preflight: fits, split, compress, escalate, in that order; statement line = rule id and title |
| [ADR-0015](ADR-0015-plan-gate-predicate-language.md) | Plan-gate predicates: three check kinds, unknown fields fail closed, path prefixes with a Windows case rule |
| [ADR-0016](ADR-0016-plan-verifier-answers.md) | Plan verifier: one JSON object of cited verdicts; uncited answers rejected and recorded; unchecked never means passed |
