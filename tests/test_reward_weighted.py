"""Weighted UX reward (default since 2026-12-07, docs/reward_design.md)
fixes the incentive defects documented in test_reward_incentive.py."""

from test_reward_incentive import _defect_config, _run  # noqa: F401
from env import SDWanEnv


def _run_w(action, rtt=20.0):
    cfg = _defect_config(rtt)
    cfg.reward_mode = "weighted_ux"
    env = SDWanEnv(cfg, seed=0)
    env.reset(seed=0)
    total = 0.0
    while True:
        _, r, term, _, _ = env.step(action)
        total += r
        if term:
            break
    return total


def test_weighted_reward_prefers_clean_link_over_congested():
    assert _run_w(1) > _run_w(0)


def test_weighted_reward_sees_sla_violations():
    assert _run_w(1, rtt=20.0) > _run_w(1, rtt=500.0)
