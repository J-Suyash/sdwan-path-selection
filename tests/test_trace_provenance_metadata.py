"""build_series provenance keys are additive: old keys, values and RNG
consumption are identical to the pre-change implementation (pure loader, no env)."""

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from env.traces import CAPACITY_ORIGIN, build_series, provenance_shares, synthetic_series
from env.traces import _fill_nan

OLD_KEYS = ("rtt_ms", "loss", "capacity", "up", "window_start")


def _reference_build_series(df, steps, rng, fallback_rtt_ms, cap_mbps, step_s=1.0):
    """Frozen copy of build_series before provenance keys were added."""
    if df is None:
        return synthetic_series(steps, rng, fallback_rtt_ms, cap_mbps)
    df = df.dropna(subset=["utc"]).sort_values("utc").reset_index(drop=True)
    if len(df) == 0:
        return synthetic_series(steps, rng, fallback_rtt_ms, cap_mbps)
    t_min = df["utc"].min()
    t_max = df["utc"].max()
    dur = pd.Timedelta(seconds=steps * step_s)
    if t_max - t_min >= dur:
        max_offset = int((t_max - t_min - dur).total_seconds()) + 1
        start_t = t_min + pd.Timedelta(seconds=float(rng.integers(0, max_offset)))
    else:
        start_t = t_min
    window = df[(df["utc"] >= start_t) & (df["utc"] < start_t + dur)]
    if window.empty:
        return synthetic_series(steps, rng, fallback_rtt_ms, cap_mbps)
    offsets = np.arange(steps, dtype=float) * step_s
    grid = start_t.floor("s") + pd.to_timedelta(offsets, unit="s")

    def reindex(col):
        idx = window["utc"].dt.floor("s")
        s = window.set_index(idx)[col]
        return s[~s.index.duplicated()].reindex(grid)

    rtt = _fill_nan(reindex("rtt_ms").to_numpy(), fallback_rtt_ms)
    loss = _fill_nan(reindex("loss_frac").to_numpy(), 0.0)
    dl = np.nan_to_num(reindex("dl_mbps").to_numpy(), nan=0.0)
    outage = reindex("outage").fillna(False).to_numpy(dtype=bool)
    capacity = np.minimum(np.maximum(dl, cap_mbps * 0.2), cap_mbps)
    capacity[outage] = 0.0
    return {
        "rtt_ms": rtt,
        "loss": np.clip(loss, 0, 1),
        "capacity": capacity,
        "up": ~outage,
        "window_start": str(grid[0]) if len(grid) else None,
    }


def _toy_df(with_site=True):
    base = pd.Timestamp("2024-01-01", tz="UTC")
    rows = []
    # 15 s throughput blocks every 180 s over ~3 h, two sites, some outages,
    # RTT/loss on a subset, one dl above cap, one below floor.
    for i in range(60):
        t0 = base + pd.Timedelta(seconds=180 * i)
        for k in range(15):
            dl = [10.0, 50.0, 150.0, 400.0][i % 4]
            rows.append(dict(utc=t0 + pd.Timedelta(seconds=k), site="a" if i % 2 else "b",
                             dl_mbps=np.float32(dl), rtt_ms=np.float32(30 + i) if k == 0 else np.float32("nan"),
                             loss_frac=np.float32("nan"), outage=(i == 7 and k < 3)))
    df = pd.DataFrame(rows)
    if not with_site:
        df = df.drop(columns="site")
    return df


@pytest.mark.parametrize("with_site", [True, False])
@pytest.mark.parametrize("steps", [60, 600, 5000, 20000])
@pytest.mark.parametrize("seed", range(8))
def test_old_keys_and_rng_state_unchanged(seed, steps, with_site):
    df = _toy_df(with_site)
    r_old, r_new = np.random.default_rng(seed), np.random.default_rng(seed)
    old = _reference_build_series(df, steps, r_old, 40.0, 200.0)
    new = build_series(df, steps, r_new, 40.0, 200.0)
    for k in OLD_KEYS:
        if isinstance(old[k], np.ndarray):
            assert old[k].dtype == new[k].dtype
            np.testing.assert_array_equal(old[k], new[k])
        else:
            assert old[k] == new[k]
    assert r_old.bit_generator.state == r_new.bit_generator.state
    # next draw also identical
    assert r_old.random() == r_new.random()


@pytest.mark.parametrize("df", [None, pd.DataFrame({"utc": pd.to_datetime([], utc=True), "dl_mbps": [], "rtt_ms": [], "loss_frac": [], "outage": []})])
def test_synthetic_paths_unchanged_and_labelled(df):
    r_old, r_new = np.random.default_rng(3), np.random.default_rng(3)
    old = _reference_build_series(df, 50, r_old, 40.0, 200.0)
    new = build_series(df, 50, r_new, 40.0, 200.0)
    for k in OLD_KEYS:
        if isinstance(old[k], np.ndarray):
            np.testing.assert_array_equal(old[k], new[k])
    assert new["synthetic_window"] is True and new["window_start"] is None
    assert not new["observed_dl"].any()
    assert (new["capacity_origin"] == CAPACITY_ORIGIN["synthetic_window"]).all()
    assert r_old.bit_generator.state == r_new.bit_generator.state


def test_window_with_no_rows_is_synthetic_not_missing_to_floor():
    df = _toy_df()
    # source span is 3 h; ask for a window that lands in empty space by dropping all rows in the tail
    df2 = pd.concat([df.iloc[:15], df.iloc[-15:]])
    for seed in range(20):
        s = build_series(df2, 600, np.random.default_rng(seed), 40.0, 200.0)
        if s["synthetic_window"]:
            assert (s["capacity_origin"] == CAPACITY_ORIGIN["synthetic_window"]).all()
            return
    pytest.skip("no empty window drawn")


def test_origin_masks_are_exclusive_and_consistent():
    df = _toy_df()
    cap = 200.0
    s = build_series(df, 5000, np.random.default_rng(1), 40.0, cap)
    o = s["capacity_origin"]
    assert not s["synthetic_window"]
    cp = s["capacity"]
    assert (cp[o == CAPACITY_ORIGIN["outage_zero"]] == 0).all()
    assert (cp[o == CAPACITY_ORIGIN["missing_to_floor"]] == cap * 0.2).all()
    assert (cp[o == CAPACITY_ORIGIN["observed_clipped_up_to_floor"]] == cap * 0.2).all()
    assert (cp[o == CAPACITY_ORIGIN["observed_clipped_down_to_cap"]] == cap).all()
    assert ((s["observed_dl"] & s["up"]) == (o <= CAPACITY_ORIGIN["observed_clipped_down_to_cap"])).all()
    # floor share = missing-to-floor + clipped-up (outage and missing are not merged)
    at_floor = (cp == cap * 0.2).sum()
    parts = ((o == CAPACITY_ORIGIN["missing_to_floor"]) | (o == CAPACITY_ORIGIN["observed_clipped_up_to_floor"])).sum()
    assert at_floor == parts
    sh = provenance_shares(s)
    assert abs(sum(v for k, v in sh.items() if k in {f"share_{n}" for n in CAPACITY_ORIGIN}) - 1.0) < 1e-9
    assert s["site"].shape == (5000,)


def test_site_key_only_when_column_exists():
    s = build_series(_toy_df(False), 600, np.random.default_rng(0), 40.0, 200.0)
    assert "site" not in s


def test_edge_hold_and_linear_gap_still_hold():
    np.testing.assert_array_equal(
        _fill_nan(np.array([np.nan, np.nan, 5, np.nan, np.nan, np.nan, 9, np.nan, np.nan]), 1.0),
        [5, 5, 5, 6, 7, 8, 9, 9, 9],
    )


PROCESSED = Path(__file__).resolve().parents[1] / "data" / "processed"


@pytest.mark.skipif(not (PROCESSED / "wetlinks.parquet").exists(), reason="processed data absent")
@pytest.mark.parametrize("source,cap,fb", [("collected", 200.0, 30.0), ("lumos5g", 300.0, 40.0), ("wetlinks", 200.0, 60.0), ("raca5g", 300.0, 40.0)])
def test_real_sources_seeded_arrays_unchanged(source, cap, fb):
    df = pd.read_parquet(PROCESSED / f"{source}.parquet")
    for seed in range(25):
        r_old, r_new = np.random.default_rng(seed), np.random.default_rng(seed)
        old = _reference_build_series(df, 3600, r_old, fb, cap)
        new = build_series(df, 3600, r_new, fb, cap)
        for k in OLD_KEYS:
            if isinstance(old[k], np.ndarray):
                np.testing.assert_array_equal(old[k], new[k])
            else:
                assert old[k] == new[k]
        assert r_old.bit_generator.state == r_new.bit_generator.state


def _hand_df(tz):
    t0 = pd.Timestamp("2024-03-01 00:00:00", tz=tz)
    S = pd.Timedelta
    rows = [
        # (offset_s, site, dl, rtt, loss, outage)
        (4, "b", 500.0, np.nan, np.nan, False),   # above cap 200 -> clipped down
        (0, "a", 10.0, 33.0, 0.1, False),         # below floor 40 -> clipped up; rtt/loss observed
        (1, "a", np.nan, np.nan, np.nan, False),  # row exists, dl NaN -> missing_to_floor
        (1.4, "b", 90.0, np.nan, np.nan, False),  # same second as previous: first row (NaN dl) wins
        (2, "a", 90.0, np.nan, np.nan, True),     # outage dominates observed dl
        (3, "a", 100.0, np.nan, np.nan, False),   # in range
    ]
    df = pd.DataFrame(
        [dict(utc=t0 + S(seconds=o), site=s, dl_mbps=np.float32(d), rtt_ms=np.float32(r),
              loss_frac=np.float32(l), outage=ou) for o, s, d, r, l, ou in rows]
    )
    return df  # deliberately unsorted


@pytest.mark.parametrize("tz", ["UTC", None])
def test_hand_checked_ordering_dedup_nan_outage(tz):
    df = _hand_df(tz)
    steps = 6  # window [00:00:00, 00:00:06): short source -> start at t_min
    s = build_series(df, steps, np.random.default_rng(0), 77.0, 200.0)
    O = CAPACITY_ORIGIN
    assert s["synthetic_window"] is False
    # second 5 has no row at all
    assert list(s["capacity_origin"]) == [
        O["observed_clipped_up_to_floor"], O["missing_to_floor"], O["outage_zero"],
        O["observed_in_range"], O["observed_clipped_down_to_cap"], O["missing_to_floor"],
    ]
    assert list(s["observed_dl"]) == [True, False, True, True, True, False]
    assert list(s["capacity"]) == [40.0, 40.0, 0.0, 100.0, 200.0, 40.0]
    assert list(s["site"]) == ["a", "a", "a", "a", "b", None]
    assert list(s["observed_rtt"]) == [True, False, False, False, False, False]
    # old behaviour preserved: rtt held at the single observation / fallback logic
    assert list(s["rtt_ms"]) == [33.0] * 6
    ref = _reference_build_series(df, steps, np.random.default_rng(0), 77.0, 200.0)
    np.testing.assert_array_equal(ref["capacity"], s["capacity"])


def test_exact_boundaries_and_outage_with_clipping():
    t0 = pd.Timestamp("2024-03-01", tz="UTC")
    rows = [  # dl, outage
        (40.0, False),    # == floor (0.2*200): in range, not clipped
        (200.0, False),   # == cap: in range, not clipped
        (39.999, False),  # just below floor: clipped up
        (200.001, False), # just above cap: clipped down
        (500.0, True),    # outage + above cap: outage dominates
        (1.0, True),      # outage + below floor: outage dominates
    ]
    df = pd.DataFrame([dict(utc=t0 + pd.Timedelta(seconds=i), site="a", dl_mbps=np.float64(d),
                            rtt_ms=np.nan, loss_frac=np.nan, outage=o) for i, (d, o) in enumerate(rows)])
    s = build_series(df, 6, np.random.default_rng(0), 50.0, 200.0)
    O = CAPACITY_ORIGIN
    assert list(s["capacity_origin"]) == [
        O["observed_in_range"], O["observed_in_range"], O["observed_clipped_up_to_floor"],
        O["observed_clipped_down_to_cap"], O["outage_zero"], O["outage_zero"],
    ]


@pytest.mark.skipif(not (PROCESSED / "wetlinks.parquet").exists(), reason="processed data absent")
@pytest.mark.parametrize("source,cap,fb", [("lumos5g", 300.0, 40.0), ("wetlinks", 200.0, 60.0)])
def test_real_sources_origin_invariants(source, cap, fb):
    """Definitional invariants of the new keys on real windows (no expected shares)."""
    df = pd.read_parquet(PROCESSED / f"{source}.parquet")
    O = CAPACITY_ORIGIN
    for seed in range(10):
        s = build_series(df, 3600, np.random.default_rng(seed), fb, cap)
        o, c = s["capacity_origin"], s["capacity"]
        if s["synthetic_window"]:
            assert (o == O["synthetic_window"]).all()
            continue
        assert ((o == O["missing_to_floor"]) == (~s["observed_dl"] & s["up"])).all()
        at_floor = (o == O["missing_to_floor"]) | (o == O["observed_clipped_up_to_floor"])
        assert (c[at_floor] == cap * 0.2).all()
        assert (c[o == O["outage_zero"]] == 0).all()
        assert (c[o == O["observed_clipped_down_to_cap"]] == cap).all()
        assert abs(sum(provenance_shares(s)[f"share_{k}"] for k in O) - 1.0) < 1e-9
