# ADR-0002 · Hand-rolled orchestrator, not an agent-framework runtime

**Status:** Accepted

## Context
The control flow `plan → ground → generate → CRITIC → revise → escalate` is fixed at design
time (Anthropic's "evaluator-optimizer" pattern). Agent-graph runtimes (LangGraph, LangChain
agents) add nondeterminism, dependency weight, and an indirection that obscures provenance.

## Decision
The orchestrator is a small, explicit, **framework-free** state machine
(`adra/orchestrator.py`). The critic is mandatory and blocking; the loop revises up to
`max_rounds` then escalates. Every node writes a provenance event.
Amended 2026-12-17 (issue 36, run API): the state machine now lives in `RunHandle._loop`
(`adra/run.py`), which `Orchestrator.run` drives; a run whose blockers all come from
deterministic grounding escalates after one critic pass, and every node emits typed
`node.started` / `node.finished` events into the run record.

## Consequences
- The loop's determinism is owned by ADRA, which is the whole point of a deterministic-first
  design; the engine is auditable line-by-line.
- If a future need genuinely requires a dynamic graph, the node contracts are stable enough
  to be wrapped without rewriting the skills.

## Amendment 2026-12-17 (issue 38): the filter runs inside the critic node
The loop keeps its nodes. The finding filter (`adra/filters.py`) runs inside the critic
node, after the deterministic and semantic passes and before the verdict decides; there is no
new stage. A playbook (declarative skill from a rules pack) runs through the same loop, with
its generate step tagged `Node.PLAYBOOK`. The judge is not a node: it compares finished runs
outside the loop (ADR-0005, amendment 2026-12-17).
