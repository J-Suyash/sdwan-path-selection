"""Cost-only reward incentive defect (accepted code-level finding, 2026-11-20).

The environment reward is cost-only: ``r_t = -cost``, where cost bills only
DELIVERED bytes (``env/sdwan_env.py`` ``_cost``: delivered_mbps -> GB x
price_per_gb). Dropped bytes are never billed, so a policy that congests a
cheap link and drops most of the offered load pays LESS than a policy that
delivers the full load on a pricier clean link. SLA violations are tracked
(``env.violations`` and step ``info``) but never enter the reward.

These tests document that defective ordering under deterministic constant
conditions. They assert CURRENT behaviour (the defect); they do not change
the reward. The training-objective fix is a user-facing research decision.

Precision note: zero delivery is not an attainable policy action here —
every class must be assigned to some link and a fluid queue always delivers
its service rate — so the defect is an incentive RANKING (congestion scored
above delivery), not a literal zero-delivery exploit.
"""

from env import SDWanConfig, SDWanEnv


def _defect_config(five_g_rtt_ms: float = 20.0) -> SDWanConfig:
    return SDWanConfig(
        underlays=("bb", "five_g"),
        classes=("interactive",),
        constant_series={
            # Cheap but far too small for the offered load: heavy drops.
            "bb": {"rtt_ms": 20.0, "loss": 0.0, "capacity_mbps": 5.0},
            # Pricier but clean and ample.
            "five_g": {
                "rtt_ms": five_g_rtt_ms,
                "loss": 0.0,
                "capacity_mbps": 200.0,
            },
        },
        fixed_load_mbps={"interactive": 40.0},
        allow_synthetic_traces=False,
        reward_mode="cost_only",
        episode_seconds=60,
    )


def _run(action: int, five_g_rtt_ms: float = 20.0):
    env = SDWanEnv(_defect_config(five_g_rtt_ms), seed=0)
    env.reset(seed=0)
    total_reward = 0.0
    while True:
        _, reward, terminated, _, _ = env.step(action)
        total_reward += reward
        if terminated:
            break
    return total_reward, env


def test_cost_only_reward_prefers_congestion_over_delivery():
    """DEFECT: assigning interactive traffic to a cheap 5 Mbps link (drops
    most of the 40 Mbps offered load, far above the 5% loss SLA) scores
    HIGHER reward than delivering everything on a clean pricier link,
    because only delivered bytes are billed."""
    reward_bb, env_bb = _run(action=0)  # bb: cheap, congested
    reward_fg, env_fg = _run(action=1)  # five_g: clean, pricier

    assert (
        env_bb.violations["interactive"] > 0
    ), "congested bb link should violate the interactive loss SLA"
    assert env_fg.violations["interactive"] == 0

    # The defective ordering: more drops -> less billed volume -> higher reward.
    assert (
        reward_bb > reward_fg
    ), "cost-only reward ranks a congested, SLA-violating link above clean delivery"


def test_cost_only_reward_is_blind_to_sla_violations():
    """DEFECT: with identical delivered bytes, the reward is exactly the
    same whether or not the SLA is violated — the violation count changes,
    the return does not."""
    # Same link, same delivered volume; only the RTT well crosses the
    # interactive delay SLA (200 ms).
    reward_ok, env_ok = _run(action=1, five_g_rtt_ms=20.0)
    reward_bad, env_bad = _run(action=1, five_g_rtt_ms=500.0)

    assert env_ok.violations["interactive"] == 0
    assert env_bad.violations["interactive"] > 0
    assert (
        reward_ok == reward_bad
    ), "SLA violations must not change a cost-only reward — that is the defect"
