# 2. Related Work (draft v0.1)

Status: every citation key resolves to an entry in references.md that was opened and checked. Claims about what a paper does are limited to what its abstract or page states. [AUTHOR/GUIDE] marks judgments only the author or his guide can make.

## 2.1 Rule-based SD-WAN path selection

Commercial SD-WAN controllers steer traffic with SLA classes. In Cisco Catalyst SD-WAN, an SLA class defines maximum jitter, latency, packet loss, or a combination, per data-plane tunnel, and drives application-aware routing [Cisco-AAR]. Tunnel quality is measured with BFD Hello probes, aggregated over a poll interval and a sliding window of buckets; in the documented defaults the system acts on loss and latency statistics once per hour (10-minute poll interval, multiplier 6, 1 s Hello interval), and the guide states these defaults suit stable networks and can be tuned for faster reaction [Cisco-BFD]. Thresholds commonly used for voice come from Cisco QoS guidance: latency up to 150 ms, jitter up to 30 ms, loss up to 1% [Cisco-QoS].

Patents describe the same family of mechanisms from several vendors. Cisco's CN106341255B maintains tunnel overlays across two or more provider networks, maps applications to overlays, and adjusts the mapping [CN106341255B]. Juniper describes dynamic application SLA metric generation and intent-based link selection [US20200382387A1] and SLA-driven WAN link selection [US11381474B1]; Versa and Palo Alto Networks describe path selection from traffic metrics and enhanced path quality measurement [US20230059537A1, US20220103466A1]. We cite these as descriptions of deployed practice, not as legal analysis. We did not find a Cisco patent on the app-route SLA mechanism itself and therefore cite Cisco's documentation for it.

Our rule baseline (Section 4.5) is a re-implementation of the threshold-plus-hold-down idea with parameters we chose. It is not Cisco's implementation, and its reaction time (seconds) is much faster than the documented Cisco defaults (hourly). This makes it a deliberately strong rule baseline. [AUTHOR/GUIDE: decide whether to also report a slow-default variant that matches the documented Cisco defaults.]

## 2.2 Learning-based overlay and path selection

Botta et al. apply reinforcement learning to dynamic overlay selection at SD-WAN edges, first with a scalable formulation [Botta23] and then with networked agents [Botta24]. Bista et al. couple a Truncated Quantile Critics agent with a neural control-barrier-function safety layer for multi-class QoS in SD-WAN, evaluated in an NS-3 testbed [Bista26b], with a companion uncertainty-aware formulation [Bista26a]. Pouryousef et al. use deep RL to choose robust path sets for traffic engineering, evaluated in simulation on real topologies [Pouryousef22]. In the Botta and Bista abstracts the evaluation environments are simulated or emulated; our reading of the abstracts is that none uses simultaneous field measurements of two real access links. [AUTHOR/GUIDE: this is a claim about absence. It needs a fuller literature search before it appears in the paper.]

Learning controllers from logged network data has precedent outside SD-WAN: Pensieve trains an adaptive-bitrate policy for video streaming [Pensieve], and Puffer publishes a large in-situ video streaming experiment and its data [Puffer].

## 2.3 Offline reinforcement learning

Offline RL learns from a fixed dataset without further interaction, which is the safe regime for network control where online exploration affects users. We use behavior cloning and conservative Q-learning [CQL] (an approach in the line of [BCQ]) as implemented in d3rlpy [d3rlpy]; the survey in [OfflineRLTutorial] frames the open problems, including distribution shift and evaluation. Off-policy evaluation in the repo uses weighted importance sampling [Precup00].

## 2.4 Public measurement datasets

Single-link datasets exist: 5G throughput and channel metrics from an Irish operator [Raca20], commercial mmWave 5G throughput [Lumos5G], and a longitudinal Starlink dataset with weather data [WetLinks]. IMDEA Networks studied 5G on public transit [Fiandrino22]. These describe one link at a time. The repo currently builds its emulator traces from Raca20, Lumos5G, WetLinks and a small own pilot capture (data/processed/*.meta.json); Puffer and the IMDEA bus data are on the shortlist but not loaded [PLANNED]. We know of no public dataset that records two links simultaneously from one device; this is the gap the paired capture fills. [AUTHOR/GUIDE: confirm with a search before claiming this.]
