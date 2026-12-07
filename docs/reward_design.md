# Reward design decision (2026-12-07)

**Decision (Suyash, on WhatsApp, 2026-12-07 ~2:25pm IST):** proceed with the
recommended user-experience-first, cost-aware reward. Exact weights are
swept at training time; his guide may adjust them later. In his words:
"we will proceed as your recommendation, make changes in future as per my
guide's suggestion."

## Problem

The previous reward was cost-only: `reward = -cost * 1e6`
(env/sdwan_env.py). An agent trained on it learns "always pick the
unmetered link" and will sit on a congested FTTH link at 300 ms RTT rather
than switch to a healthy 5G link. It ignores every quantity a user feels.
That made it a defect, not a design choice.

## Design

`reward_mode = "weighted_ux"` (new default in `SDWanConfig`):

```
reward = -( w_rtt  * mean_c(delay  / sla_delay,  clip 3)
          + w_loss * mean_c(loss   / sla_loss,   clip 3) )
         - w_cost * cost_usd * 1e3
         + w_tput * mean(delivered / offered,    clip 1)
```

- **RTT (w=0.5)** and **loss (w=0.35)** lead: these are what makes
  FTTH-vs-5G switching meaningful (calls, gaming, browsing, streams).
- **Cost (w=0.1)**: small; a metered link (Airtel mobile, or any
  per-GB-priced underlay) is chosen only when clearly better.
- **Throughput (w=0.05)**: minor tiebreaker via delivery ratio
  (delivered/offered), which matters for bulk.
- Ratios are normalized by each app class's SLA thresholds
  (`SDWanConfig.sla`), so the reward is dimensionless and directly tied to
  "did the user notice" per class. Clipping at 3x prevents single
  catastrophic steps from dominating gradients.

`reward_mode = "cost_only"` preserves the legacy behavior for reproduction
of earlier numbers.

## Rationale recorded for the paper

"User-experience-first, cost-aware": the agent minimizes how often any
traffic class misses its SLA, accepts a metered link only when the
experience gain clearly outweighs the price, and uses throughput only to
break ties. The weights are hyperparameters swept in the evaluation
(Section: Eval protocol), not a tuned secret.

## Data independence

Raw captures (capture.csv, paired frames) contain measurements only - no
reward. Re-weighting later requires only retraining, never recapture.
