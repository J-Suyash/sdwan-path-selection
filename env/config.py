"""Configuration for the SD-WAN emulator.

Values in this module are experiment defaults and explicit assumptions, not
empirical enterprise-wide parameters. Evidence and confidence are tracked in
``docs/parameter_registry.csv``.
"""

import math
from dataclasses import dataclass, field

from env.workload import DEFAULT_BRANCH_PROFILES, BranchProfile


@dataclass
class SDWanConfig:
    # Topology
    underlays: tuple[str, ...] = ("bb", "five_g", "leo")
    classes: tuple[str, ...] = ("voice", "video", "interactive", "bulk")
    decision_interval_s: float = 1.0
    episode_seconds: int = 3600
    history_s: int = 10

    # Workload scenario. The profile is intentionally configurable; there is
    # no universal enterprise population or daily curve.
    branch_profiles: dict[str, BranchProfile] = field(
        default_factory=lambda: dict(DEFAULT_BRANCH_PROFILES)
    )
    primary_profile: str = "medium"
    workload_regime: str | None = None

    # Link speeds (capacity caps, Mbps)
    cap_mbps: dict[str, float] = field(
        default_factory=lambda: {"bb": 200.0, "five_g": 300.0, "leo": 200.0}
    )

    # Prices (per GB, model parameters per Section 11.4)
    price_per_gb: dict[str, float] = field(
        default_factory=lambda: {"bb": 0.02, "five_g": 0.15, "leo": 0.08}
    )

    # SLA thresholds per class: delay ms, jitter ms, loss fraction
    sla: dict[str, tuple[float, float, float]] = field(
        default_factory=lambda: {
            "voice": (150.0, 30.0, 0.01),
            "video": (150.0, 40.0, 0.02),
            "interactive": (200.0, 50.0, 0.05),
            "bulk": (float("inf"), float("inf"), 1.0),
        }
    )

    # Reward design (decision recorded in docs/reward_design.md, 2026-12-07,
    # approved by Suyash): user-experience-first, cost-aware. Weighted mix of
    # per-class SLA-normalized delay and loss, a small cost term so metered
    # links are used only when clearly better, and a minor delivery-ratio
    # tiebreaker. "cost_only" preserves the legacy behavior for reproduction.
    reward_mode: str = "weighted_ux"  # "weighted_ux" | "cost_only"
    reward_weights: dict[str, float] = field(
        default_factory=lambda: {
            "rtt": 0.5, "loss": 0.35, "cost": 0.1, "throughput": 0.05
        }
    )
    # Scale applied to the per-step USD cost inside the weighted reward
    # (costs are tiny fractions of a cent per step; this brings the term
    # into the same numeric range as the SLA ratios).
    reward_cost_scale: float = 1e3

    # Violation budgets per class (fraction of seconds allowed) and
    # switch budget (switches per minute per class)
    epsilon: dict[str, float] = field(
        default_factory=lambda: {
            "voice": 0.01,
            "video": 0.02,
            "interactive": 0.03,
            "bulk": 1.0,
        }
    )
    max_switches_per_min: float = 2.0

    # Legacy scalar traffic inputs retained for compatibility with older
    # experiments. The hierarchical WorkloadGenerator is the active model.
    voice_call_kbps: float = 64.0
    voice_calls: tuple[int, int] = (3, 12)
    video_mbps: tuple[float, float] = (1.0, 4.0)
    interactive_mbps: tuple[float, float] = (0.5, 3.0)
    bulk_mbps: tuple[float, float] = (5.0, 30.0)

    # Bounded fluid queue approximation. The buffer is expressed as seconds
    # of nominal capacity so it scales across underlays.
    queue_buffer_s: float = 0.25
    # Optional matched-mode override: explicit per-underlay buffer sizes
    # in bytes, used by cross-engine cases to mirror the testbed's
    # per-path packet limits (limit_packets * packet_bytes). When set,
    # it replaces the cap_mbps * queue_buffer_s sizing.
    queue_buffer_bytes: dict[str, float] | None = None
    queue_discipline: str = "fifo-fluid"
    transport_approximation: str = "fluid-rate-v1"

    # Matched-run harness inputs (cross-engine scaffolding). These change
    # INPUTS ONLY: the fluid queue, switching model and workload model are
    # untouched. constant_series replaces trace loading with fixed
    # per-underlay conditions (rtt_ms / loss fraction / capacity_mbps) so a
    # matched case can pin the values in docs/testbed_match.md; provenance
    # is reported as "constant-matched". fixed_load_mbps replaces the
    # hierarchical WorkloadGenerator's offered rates with fixed per-class
    # rates. Neither is set by any default experiment.
    constant_series: dict[str, dict[str, float]] | None = None
    fixed_load_mbps: dict[str, float] | None = None
    # load_stop_s: optional send-window end for matched runs. When set
    # together with fixed_load_mbps, offered load drops to zero at this
    # time and stays zero (a zero-load drain phase). Input-only change.
    load_stop_s: float | None = None

    # No switching transient is assumed without measured calibration rows.
    # See data/switching_calibration_template.csv and docs/workload_model_spec.md.
    switching_calibration_path: str | None = None

    # Delay semantics. Every trace delay input (WetLinks ``ping_avg``,
    # Raca5G ``PINGAVG``, LENS ``rtt``, collected/RIPE ping) is a
    # round-trip ping measurement, verified per source in
    # docs/parameter_registry.csv. The SLA delay thresholds are one-way
    # (ITU-T G.114; proposal Section 7). One-way delay is therefore
    # round-trip / 2 under a symmetric-path assumption; queueing delay is
    # already one-way. Asymmetry and downlink-only RTT split are
    # recorded as limitations pending Mininet calibration.
    oneway_delay_factor: float = 0.5

    # Trace handling
    data_root: str = "data/processed"
    # Synthetic trace fallback stays on by default so demos and unit
    # tests run without the processed parquets. Set False to refuse any
    # underlay whose real trace cannot be loaded or windowed, so a
    # validation run cannot silently execute on synthetic inputs.
    allow_synthetic_traces: bool = True
    # When True, episode windows are drawn from inside a single measurement
    # run (per underlay) whenever the source carries run identity, so an
    # episode never stitches unrelated runs together. Default False keeps
    # legacy window sampling unchanged.
    run_bounded_windows: bool = False
    underlay_source: dict[str, str] = field(
        default_factory=lambda: {
            "bb": "collected",
            "five_g": "lumos5g",
            "leo": "wetlinks",
        }
    )
    fallback_rtt_ms: dict[str, float] = field(
        default_factory=lambda: {"bb": 30.0, "five_g": 40.0, "leo": 60.0}
    )

    def __post_init__(self) -> None:
        if self.primary_profile not in self.branch_profiles:
            raise ValueError(
                f"unknown primary_profile {self.primary_profile!r}; "
                f"choose from {sorted(self.branch_profiles)}"
            )
        if self.decision_interval_s <= 0 or self.episode_seconds <= 0:
            raise ValueError("decision_interval_s and episode_seconds must be positive")
        steps = self.episode_seconds / self.decision_interval_s
        if not math.isclose(steps, round(steps), rel_tol=0.0, abs_tol=1e-9):
            raise ValueError(
                "episode_seconds must be an integer multiple of decision_interval_s"
            )
        if self.queue_buffer_s < 0:
            raise ValueError("queue_buffer_s must be non-negative")
        if self.queue_buffer_bytes is not None:
            missing = set(self.underlays) - set(self.queue_buffer_bytes)
            if missing:
                raise ValueError(
                    f"queue_buffer_bytes missing underlays: {sorted(missing)}"
                )
            for underlay, size in self.queue_buffer_bytes.items():
                if size <= 0:
                    raise ValueError(
                        f"queue_buffer_bytes[{underlay!r}] must be positive"
                    )
        if self.constant_series is not None:
            missing = set(self.underlays) - set(self.constant_series)
            if missing:
                raise ValueError(
                    f"constant_series missing underlays: {sorted(missing)}"
                )
            for underlay, spec in self.constant_series.items():
                for key in ("rtt_ms", "loss", "capacity_mbps"):
                    if key not in spec:
                        raise ValueError(
                            f"constant_series[{underlay!r}] missing {key!r}"
                        )
                if spec["rtt_ms"] < 0 or spec["capacity_mbps"] <= 0:
                    raise ValueError(
                        f"constant_series[{underlay!r}] rtt/capacity invalid"
                    )
                if not 0.0 <= spec["loss"] <= 1.0:
                    raise ValueError(
                        f"constant_series[{underlay!r}] loss must be in [0, 1]"
                    )
        if self.fixed_load_mbps is not None:
            missing = set(self.classes) - set(self.fixed_load_mbps)
            if missing:
                raise ValueError(
                    f"fixed_load_mbps missing classes: {sorted(missing)}"
                )
            for cls, rate in self.fixed_load_mbps.items():
                if rate < 0:
                    raise ValueError(
                        f"fixed_load_mbps[{cls!r}] must be non-negative"
                    )
        if self.load_stop_s is not None:
            if self.fixed_load_mbps is None:
                raise ValueError("load_stop_s requires fixed_load_mbps")
            if self.load_stop_s < 0:
                raise ValueError("load_stop_s must be non-negative")
        if not 0 < self.oneway_delay_factor <= 1:
            raise ValueError("oneway_delay_factor must be in (0, 1]")
        for underlay, rtt in self.fallback_rtt_ms.items():
            if rtt <= 0:
                raise ValueError(f"fallback_rtt_ms[{underlay!r}] must be positive")
        if self.workload_regime not in {None, "low", "normal", "peak", "stress"}:
            raise ValueError(
                "workload_regime must be low, normal, peak, stress, or None"
            )

    @property
    def episode_steps(self) -> int:
        return round(self.episode_seconds / self.decision_interval_s)

    @property
    def episode_duration_s(self) -> float:
        return self.episode_steps * self.decision_interval_s

    @property
    def history_steps(self) -> int:
        return max(1, math.ceil(self.history_s / self.decision_interval_s))
