
import numpy as np
import pandas as pd

from env.traces import build_series, derive_run_ids, run_split, synthetic_series


def _frame():
    t0 = pd.Timestamp("2024-01-01", tz="UTC")
    rows = []
    for run, start in [("1", t0), ("2", t0 + pd.Timedelta(days=1))]:
        for i in range(100):
            rows.append({
                "utc": start + pd.Timedelta(seconds=i),
                "rtt_ms": 50.0,
                "loss_frac": 0.0,
                "dl_mbps": 100.0,
                "outage": False,
                "meta": f"driving/run_{run}",
            })
    return pd.DataFrame(rows)


def test_derive_run_ids_from_meta():
    ids = derive_run_ids(_frame())
    assert ids is not None
    assert set(ids.dropna().unique()) == {"1", "2"}


def test_run_bounded_window_stays_in_one_run():
    rng = np.random.default_rng(0)
    out = build_series(_frame(), steps=60, rng=rng, fallback_rtt_ms=30.0,
                       cap_mbps=200.0, run_bounded=True)
    assert out["run_id"] in {"1", "2"}
    assert out["window_start"] is not None
    start = pd.Timestamp(out["window_start"])
    t0 = pd.Timestamp("2024-01-01", tz="UTC")
    if out["run_id"] == "1":
        assert start < t0 + pd.Timedelta(days=1)
    else:
        assert start >= t0 + pd.Timedelta(days=1)
    assert bool(np.asarray(out["observed_dl"]).all())


def test_run_bounded_without_run_info_degrades_softly():
    t0 = pd.Timestamp("2024-01-01", tz="UTC")
    df = pd.DataFrame([
        {"utc": t0 + pd.Timedelta(seconds=i), "rtt_ms": 50.0,
         "loss_frac": 0.0, "dl_mbps": 100.0, "outage": False}
        for i in range(200)
    ])
    rng = np.random.default_rng(0)
    out = build_series(df, steps=60, rng=rng, fallback_rtt_ms=30.0,
                       cap_mbps=200.0, run_bounded=True)
    assert out["run_id"] is None
    assert out["window_start"] is not None
    assert bool(np.asarray(out["observed_dl"]).all())


def test_legacy_default_has_no_run_id():
    rng = np.random.default_rng(0)
    out = build_series(_frame(), steps=60, rng=rng, fallback_rtt_ms=30.0,
                       cap_mbps=200.0)
    assert out["run_id"] is None


def test_run_split_deterministic_disjoint():
    ids = [f"run_{i}" for i in range(50)]
    labels1 = [run_split(r) for r in ids]
    labels2 = [run_split(r) for r in ids]
    assert labels1 == labels2
    assert set(labels1) <= {"train", "heldout"}
    assert 0 < labels1.count("heldout") < 50


def test_synthetic_series_has_run_id_key():
    rng = np.random.default_rng(0)
    out = synthetic_series(60, rng, 30.0, 200.0)
    assert out["run_id"] is None
