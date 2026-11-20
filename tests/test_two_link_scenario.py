"""Two-link (broadband + 5G) core scenario: config-driven underlay subset.

The env, dataset generation and offline evaluation already derive action
and observation sizes from cfg.underlays; these tests pin the two-link
core scenario (K2 adaptation) so the satellite extension stays out of
the core path without removing any three-link code.
"""

import importlib.util
from pathlib import Path

import numpy as np

from env import SDWanConfig, SDWanEnv

REPO_ROOT = Path(__file__).resolve().parents[1]
TWO = ("bb", "five_g")
OBS_DIM_2 = 2 * 6 + 4 * 4 + 2 + 4 + 2  # 36


def _load_script(name):
    spec = importlib.util.spec_from_file_location(
        name, REPO_ROOT / "scripts" / f"{name}.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_two_link_env_dimensions():
    cfg = SDWanConfig(underlays=TWO)
    env = SDWanEnv(cfg, seed=3)
    assert env.K == 2
    obs, _ = env.reset(seed=3)
    assert obs.shape == (OBS_DIM_2,)
    assert env.K ** len(cfg.classes) == 16


def test_two_link_episode_records_provenance():
    cfg = SDWanConfig(underlays=TWO)
    env = SDWanEnv(cfg, seed=3)
    env.reset(seed=3)
    for _ in range(5):
        env.step(0)
    assert set(env.trace_provenance) == set(TWO)
    assert set(env.trace_window_start) == set(TWO)


def test_two_link_run_bounded_windows():
    cfg = SDWanConfig(underlays=TWO, run_bounded_windows=True)
    env = SDWanEnv(cfg, seed=3)
    env.reset(seed=3)
    assert set(env.trace_run_id) == set(TWO)


def test_two_link_generate_and_load(tmp_path):
    gd = _load_script("generate_datasets")
    env = SDWanEnv(SDWanConfig(underlays=TWO), seed=11)
    policy = gd.policies_for_dataset("d2")[0]
    out_dir = tmp_path / "d2"
    out_dir.mkdir()
    row = gd.run_episode(env, policy, "d2", 0, str(out_dir), 11)
    assert row["rows"] == env.cfg.episode_steps

    from offline.learner import load_transitions

    transitions = load_transitions("d2", data_root=str(tmp_path))
    assert transitions["observations"].shape[1] == OBS_DIM_2
    assert int(np.asarray(transitions["actions"]).max()) < 16
    split_group = transitions["frame"]["split_group"].iloc[0]
    assert "trace_window_start" in split_group
