# Learning Real-Link Path Selection for SD-WAN from Paired Field Measurements
### Paper skeleton - section owners, status, and drafted methodology. Target compile: IEEE conference format (2 col). Venue shortlist at bottom.

Status legend: [drafted] [partial] [placeholder]

---

## Abstract [placeholder]
One paragraph: problem (static rule-based SD-WAN path selection reacts poorly to real link dynamics), approach (offline RL trained on paired simultaneous measurements of two real links - fiber FTTH and 5G - collected with a purpose-built open capture pipeline), headline result (TBD after training), contribution claim (first paired dual-link real-measurement dataset from Indian consumer links + offline-RL path selection validated on live traffic).

## 1. Introduction [partial]
- SD-WAN path selection is rule-based in practice: static thresholds on RTT/loss.
- Real access links (consumer FTTH, 5G) exhibit non-stationary behavior rules handle poorly.
- RL is attractive but online exploration on production traffic is unsafe; offline RL from logged behavior is the practical route.
- Gap: no public dataset has two links measured simultaneously from one device; dual-link decision data must be self-collected.
- Contributions: (1) capture methodology + tooling for paired multi-link measurement (laptop + rooted Android, open scripts); (2) paired Jio-FTTH/Jio-5G dataset with RTT/loss/jitter/throughput/protocol-timings/traceroute/5G signal metrics; (3) offline-RL path selector (BC/CQL baseline) evaluated on held-out real sessions against rule baselines; (4) live validation on real traffic.

## 2. Related Work [partial]
- Bista 2026: safe RL for SD-WAN (TQC + control barrier functions, NS-3). See sections/02_related_work.md.
- Botta 2023/2024: RL overlay selection at SD-WAN edges (verified titles; evaluation setup not yet read, see sections/02_related_work.md).
- Lumos5G (UMN): commercial 5G throughput measurement; single link, no paired alternative path. Used for pretraining.
- UCC 5G dataset (MMSys 2020): production-network 5G throughput + channel metrics; single link.
- IMDEA 5G bus dataset: rare public 5G WITH latency, under mobility; single link.
- Puffer (Stanford): per-session throughput/RTT for video streaming; not link-paired.
- Offline RL: BCQ/CQL (cite Kumar et al.), OPE via WIS.

## 3. Measurement methodology [drafted - source of truth is this section]
**Scenario.** Stationary indoor setup; mobility out of scope (future work).
**Links.** Link A: Jio FTTH (fiber), laptop on router wifi (SSID recorded per session). Link B: Jio 5G mobile (NR-SA, band n78 observed), measured on a rooted Android phone (Motorola Edge 40) running an on-device collector (Termux), after USB/WiFi tethering proved unreliable. Airtel LTE (second SIM) contributes signal metrics only (limited data plan).
**Instrumentation.** Two collectors (same row schema, epoch-ms + IST timestamps):
- Laptop (Python, systemd): per-link ping probes 1/s bound per interface (RTT, loss, jitter); byte-capped HTTP downloads (25 MB) and uploads (5 MB) every 300 s per link against fixed endpoints (Cloudflare speed test), capturing DNS/TCP-connect/TLS-handshake/TTFB timings on every transfer; per-link traceroute every 900 s with path-change detection; per-interface /proc/net/dev counters every 10 s; system load sampling.
- Phone (Python in Termux): same probes/transfers over mobile data; per-SIM signal metrics (RSRP/RSRQ/SINR/band/PCI) via Android telephony dumps every 60 s.
**Isolation.** No other traffic on measured links during capture; laptop-side guard watches non-capture interface counters and flags contaminated windows (dirty flag in session metadata). Phone WiFi disabled so all phone traffic is mobile data.
**Reproducibility.** Raw capture.csv files are append-only and immutable; per-session session.json records endpoints, tool versions, config, interfaces, public IPs/ASNs, mobility; derived datasets are rebuilt from raw by scripts; everything committed to the repo branch daily.
**Statistics.** Per-session summaries report mean/median/p95/std and 95% CI for RTT and throughput; loss %; mean jitter.

## 4. Dataset [partial]
- Own captures: nightly unattended sessions (target >=4 h/night), per-second paired frames built by scripts/build_paired_dataset.py.
- Public pretraining corpora: Lumos5G (loader in repo), UCC 5G, IMDEA 5G (latency), Puffer (optional). Schema mapping table TBD.
- Table 1 (placeholder): sessions x hours x rows per link, dirty-window rate.

## 5. Method [partial - reward weights are an author decision, not tuned; see paper/sections/03_system_design.md]
- Problem formulation: discrete action = path choice per app class; state = per-link sliding-window features (RTT/jitter/loss/throughput + signal); action cost = switch penalty.
- Offline RL: Discrete BC and Discrete CQL baselines (d3rlpy), WIS evaluation; behavior policy = rule controller logs.
- Reward: weighted_ux default approved by the author 2026-12-07 (RTT 0.5, loss 0.35, cost 0.1, throughput 0.05; docs/reward_design.md). Weights are to be swept; not tuned.
- Safety: hard switch-rate limiter + fallback-to-rule override (design from Bista's safety layer, simplified).

## 6. Evaluation protocol [partial]
- Temporal split: train on sessions 1..N, evaluate on session N+1 (held-out night).
- Baselines: lowest-RTT rule, highest-throughput rule, sticky-single-link, behavior-cloning policy.
- Metrics: per-app SLA violation rate, switch count, mean/p95 RTT per class, cost; with CIs across episodes.
- Live validation: trained policy drives real test downloads via the real-link runner, respecting data/time caps.

## 7. Results [placeholder]
Tables: offline WIS vs baselines; held-out-session results; live-validation results.

## 8. Limitations [drafted]
Single city/operator pair; stationary only; phone-side clock vs laptop clock skew bounded by NTP (~tens of ms) and recorded, not corrected; 5G measurements via on-device collector (no tether) so phone CPU/network-stack effects are part of the measured path.

## 9. Future work [drafted]
BSNL FTTH third link (collector already N-link, config-only); Airtel mobile as third measured link with light data policy; mobility captures (vehicle); LEO/satellite extension (code preserved).

## References [see paper/references.md: verified entries only; sections 2-4 drafted in paper/sections/]
Bista 2026; Botta 2024; Lumos5G; UCC 5G (MMSys'20); IMDEA 5G; Puffer; CQL (Kumar 2020); BCQ (Fujimoto 2019); WIS (Precup 2000).

---
## Venue shortlist (decide with supervisor)
1. IEEE Access - fast, broad, realistic for a first paper.
2. IFIP/IEEE IM or NOMS - network management audience, harder.
3. IEEE COMSNETS - India-based, strong fit for Indian consumer-link measurement.
4. ACM CoNEXT student workshop - ambitious.
