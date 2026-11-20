# Next-step design recommendation — status: UNRESOLVED, awaiting user engagement

Date: 2026-11-20. Branch: instinct/reproducibility-diagnostics.
This note preserves a candidate design direction and its open questions.
Nothing here is an adopted decision, and no code has been changed to
implement it.

## Provenance

SDWAN_Updated_Action_Plan.md is design evidence found in this repo.
Its authorship and whether the user approved its choices are NOT
verified; do not attribute its design to the user without confirming
with him. Git history of the file is recorded in the commit message
that adds this note.

## Candidate direction (unverified)

Constrained MDP, as sketched in the action plan (section 6):
keep r_t = -cost, add c_t = per-class SLA violation vector vs cfg.sla
thresholds, optimise with Lagrangian average-constraint learning
(distinct from any runtime safety shield); CQL and IQL as offline
learners, behaviour cloning as imitation baseline, FQE/WIS for
off-policy evaluation. Parameters (SLA thresholds, link prices) would
come from env/config.py, pending the user's confirmation that those
values are his intended operating points.

## Open checks before this can be called a fix

1. Constraint budgets: what average violation rate per class is
   acceptable is not specified in any verified source.
2. Feasibility: whether any policy can satisfy all constraints under
   measured link conditions is unknown.
3. Class coverage: the live harness and L1 session ran a single bulk
   class only; nothing about the 4-class policy has been exercised live.
4. Offline support: the 28 deterministic L1 flows provide no randomized
   exploratory support. The --assignment random mode (45354a2) is code
   capability, not collected data; WIS requires behaviour probabilities
   from actually collected exploratory runs.
5. Optimizer: Lagrangian multipliers do not guarantee feasible learning
   or correct ranking; this needs verification against the plan's gates.
6. Delivery incentive: bulk's 100% loss threshold may leave a
   drop/zero-delivery incentive unresolved. The config alone does not
   establish that this is intended semantics.
7. State/action mapping: live ping RTTs and short-flow goodput do not
   reproduce class-specific queue/workload observations; the mapping
   from live measurements to env observations remains open beyond the
   already-flagged capacity-feature question.

## Current pinned state

- Reward defect pinned by tests/test_reward_incentive.py (commit
  9490a9c), asserting current behaviour only; no reward, wrapper, or
  training change is made or pending.
- L1 session artifacts and descriptive analysis:
  data/live/l1_20261120_1320/ (ANALYSIS.md, l1_analysis.json, raw CSVs).
- Boundaries: no live traffic without fresh per-session user approval;
  no route/firewall/system changes; no training on filled/synthetic
  data presented as measured.
