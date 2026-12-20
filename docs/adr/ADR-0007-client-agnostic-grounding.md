# ADR-0007 · Client-agnostic grounding; no client/domain in the engine

**Status:** Accepted

## Context
ADRA must serve any client without code changes, and (as a public OSS tool) must contain no
real client and no single-industry framing.

## Decision
A *client* is a governance suite (conventions, ADRs, CI standards, glossary, incident cases)
the engine grounds on. The active suite is selected by `ADRA_CLIENT_DIR` (or
`Settings.client_dir`) and defaults to a bundled **fictional, industry-neutral** client
(Northwind Data Platform). The rubric references the suite by id; prompts cite it; the engine
code does not change per client. No real client, mining, or domain-specific framing ships in
the engine.

## Consequences
- Retargeting a client is configuration + a governance folder, not a fork.
- The engine is safe to open-source: the only bundled client is fictional and neutral.
- Multi-industry synthetic clients can be added under `adra/clients/synthetic/`.

## Amendment 2026-12-17 (issue 38): rules packs carry a team's rules
Retargeting is now also possible through rules packs (`--pack`, `Settings.rules_packs`):
a folder with `pack.yaml` and optional rubric overrides, prompts, standards, a language
policy, filter rules and playbooks, validated against `docs/contracts/adra-rules-pack.schema.json`.
A pack is data only: YAML is read with the safe loader, files outside the layout, links and
anything shaped like a credential are refused, and a `${VAR}` stays literal text, so a pack
can neither run code nor read a secret. `ADRA_CLIENT_DIR` keeps its meaning as the standards
suite; when that folder also holds a `pack.yaml` it is loaded as the first rules pack, and a
folder without one stays a plain suite. `ADRA_CLIENT_DIR` is read only by `load_settings`;
`Settings()` defaults to the bundled suite without reading the environment.
