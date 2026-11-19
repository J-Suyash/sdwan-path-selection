"""Trace loading for the emulator: turn processed Parquet files into
per-second series for an episode (proposal Sections 10.1, 11.1)."""

import hashlib
import re
from pathlib import Path

import numpy as np
import pandas as pd


# Mutually exclusive per-second origin of `capacity` (provenance metadata only;
# it does not change any value). Outage dominates; "missing_to_floor" means no
# throughput observation that second (capacity held at the 0.2*cap floor), which
# is different from an observed value that was clipped.
CAPACITY_ORIGIN = {
    "observed_in_range": 0,
    "observed_clipped_up_to_floor": 1,
    "observed_clipped_down_to_cap": 2,
    "missing_to_floor": 3,
    "outage_zero": 4,
    "synthetic_window": 5,
}


def provenance_shares(series: dict) -> dict[str, float]:
    """Per-window shares of each capacity origin and observed-mask coverage."""
    origin = series["capacity_origin"]
    n = max(len(origin), 1)
    out = {f"share_{k}": float((origin == v).sum()) / n for k, v in CAPACITY_ORIGIN.items()}
    for k in ("observed_dl", "observed_rtt", "observed_loss"):
        out[f"share_{k}"] = float(series[k].sum()) / n
    return out


def load_source_df(data_root: str, source: str) -> pd.DataFrame:
    path = Path(data_root) / f"{source}.parquet"
    return pd.read_parquet(path)


def _fill_nan(arr: np.ndarray, fallback: float) -> np.ndarray:
    out = arr.astype(float).copy()
    mask = np.isnan(out)
    if mask.all():
        out[:] = fallback
    else:
        idx = np.arange(len(out))
        out[mask] = np.interp(idx[mask], idx[~mask], out[~mask])
    return out


def derive_run_ids(df: pd.DataFrame) -> pd.Series | None:
    """Best-effort per-row run identity for provenance and run-level splits.

    Uses an explicit ``run_id`` column when present; otherwise parses a
    trailing ``/run_<id>`` marker from the ``meta`` column (the Lumos5G
    loader writes ``<mobility>/run_<run_num>`` there). Returns None when
    the source carries no run identity.
    """
    if "run_id" in df.columns:
        return df["run_id"].astype(str)
    if "meta" in df.columns:
        extracted = df["meta"].astype(str).str.extract(r"/run_(\S+)\s*$")[0]
        if extracted.notna().any():
            return extracted
    return None


def run_split(run_id: str, salt: int = 20261120, train_frac: float = 0.8) -> str:
    """Deterministic run-level train/held-out partition.

    A pure function of (run_id, salt): reproducible, and independent of
    episode order, labels and outcomes. Changing the salt or the run id
    set is a new split version, not a silent reshuffle.
    """
    digest = hashlib.md5(f"{salt}:{run_id}".encode()).hexdigest()
    return "train" if int(digest, 16) % 1_000_000 < train_frac * 1_000_000 else "heldout"


def build_series(
    df: pd.DataFrame | None,
    steps: int,
    rng: np.random.Generator,
    fallback_rtt_ms: float,
    cap_mbps: float,
    step_s: float = 1.0,
    run_bounded: bool = False,
) -> dict[str, np.ndarray]:
    """Sample a contiguous episode window; tile if the source is short.

    With ``run_bounded=True`` and a derivable run identity, the window is
    drawn from inside a single randomly chosen run, so an episode never
    stitches together unrelated measurement runs. Default False keeps the
    legacy behaviour unchanged.
    """
    if df is None:
        return synthetic_series(steps, rng, fallback_rtt_ms, cap_mbps)
    df = df.dropna(subset=["utc"]).sort_values("utc").reset_index(drop=True)
    if len(df) == 0:
        return synthetic_series(steps, rng, fallback_rtt_ms, cap_mbps)

    run_id_used = None
    if run_bounded:
        run_ids = derive_run_ids(df)
        if run_ids is not None:
            run_ids = run_ids.reindex(df.index)
            choices = sorted(run_ids.dropna().unique())
            if choices:
                run_id_used = str(choices[int(rng.integers(0, len(choices)))])
                df = df[run_ids == run_id_used].reset_index(drop=True)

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

    def reindex(col: str) -> pd.Series:
        idx = window["utc"].dt.floor("s")
        s = window.set_index(idx)[col]
        return s[~s.index.duplicated()].reindex(grid)

    rtt_raw = reindex("rtt_ms").to_numpy()
    loss_raw = reindex("loss_frac").to_numpy()
    dl_raw = reindex("dl_mbps").to_numpy()
    rtt = _fill_nan(rtt_raw, fallback_rtt_ms)
    loss = _fill_nan(loss_raw, 0.0)
    dl = np.nan_to_num(dl_raw, nan=0.0)
    outage = reindex("outage").fillna(False).to_numpy(dtype=bool)

    floor = cap_mbps * 0.2
    capacity = np.minimum(np.maximum(dl, floor), cap_mbps)
    capacity[outage] = 0.0

    # Provenance only: read-only views of the same arrays; no RNG use and no
    # change to the values above.
    observed_dl = ~np.isnan(dl_raw.astype(float))
    origin = np.full(steps, CAPACITY_ORIGIN["missing_to_floor"], dtype=np.int8)
    origin[observed_dl] = CAPACITY_ORIGIN["observed_in_range"]
    origin[observed_dl & (dl_raw < floor)] = CAPACITY_ORIGIN["observed_clipped_up_to_floor"]
    origin[observed_dl & (dl_raw > cap_mbps)] = CAPACITY_ORIGIN["observed_clipped_down_to_cap"]
    origin[outage] = CAPACITY_ORIGIN["outage_zero"]
    out = {
        "rtt_ms": rtt,
        "loss": np.clip(loss, 0, 1),
        "capacity": capacity,
        "up": ~outage,
        "window_start": str(grid[0]) if len(grid) else None,
        "synthetic_window": False,
        "observed_dl": observed_dl,
        "observed_rtt": ~np.isnan(rtt_raw.astype(float)),
        "observed_loss": ~np.isnan(loss_raw.astype(float)),
        "capacity_origin": origin,
    }
    out["run_id"] = run_id_used
    if "site" in window.columns:
        # Raw per-second label from the source's own `site` column (what the
        # label means is source-specific); None where no row exists.
        site = reindex("site").to_numpy(dtype=object)
        out["site"] = np.where(pd.isna(site), None, site)
    return out


def synthetic_series(
    steps: int, rng: np.random.Generator, fallback_rtt_ms: float, cap_mbps: float
) -> dict[str, np.ndarray]:
    """Smooth random-walk series used when no trace file exists."""
    rtt = np.clip(
        np.full(steps, fallback_rtt_ms) + np.cumsum(rng.normal(0, 1.5, steps)),
        5,
        500,
    )
    loss = np.clip(rng.normal(0.002, 0.003, steps), 0, 0.05)
    capacity = np.full(steps, cap_mbps * rng.uniform(0.6, 1.0))
    return {
        "rtt_ms": rtt,
        "loss": loss,
        "capacity": capacity,
        "up": np.ones(steps, dtype=bool),
        "window_start": None,
        "synthetic_window": True,
        "observed_dl": np.zeros(steps, dtype=bool),
        "observed_rtt": np.zeros(steps, dtype=bool),
        "observed_loss": np.zeros(steps, dtype=bool),
        "capacity_origin": np.full(
            steps, CAPACITY_ORIGIN["synthetic_window"], dtype=np.int8
        ),
        "run_id": None,
    }
