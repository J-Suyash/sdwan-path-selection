# References (verified)

Every entry below was opened and its title/authors/venue checked against the
URL shown on 2026-12-07 (DOI metadata via Crossref where noted, or the
publisher/arXiv/USENIX page). If an entry is added later it must be verified
the same way. Entries marked (unverified mapping) have a real source but one
claim about them still needs the author's check.

## Rule-based SD-WAN (vendor documentation and patents)
- [Cisco-AAR] Cisco Catalyst SD-WAN Policies Configuration Guide 26.x, "SLA" (Application-Aware Routing). https://www.cisco.com/c/en/us/td/docs/routers/sdwan/26x-later/policies/policies-configuration-guide/AAR/sla-aar.html
- [Cisco-BFD] Same guide, "Data plane tunnel performance monitoring" (BFD Hello probes, poll interval, multiplier, sliding window). https://www.cisco.com/c/en/us/td/docs/routers/sdwan/26x-later/policies/policies-configuration-guide/AAR/configure-the-monitoring-of-data-plane-tunnel-performance.html
- [Cisco-QoS] Cisco, "Deploying Quality of Service for Converged Networks" white paper (voice: latency <= 150 ms, jitter <= 30 ms, loss <= 1%). https://www.cisco.com/en/US/technologies/tk543/tk759/technologies_white_paper0900aecd8019f3e0.pdf
- [CN106341255B] Cisco Technology Inc., "Intelligent Wide Area Network (IWAN)", granted CN patent, priority 2015-07-07 (inventors per Google Patents). Describes mapping specific applications to tunnel overlays across two or more provider networks and adjusting that mapping. https://patents.google.com/patent/CN106341255B/en
- [US11425048B2] Cisco Technology Inc., "Using throughput mode distribution as a proxy for quality of experience and path selection in the internet". https://patents.google.com/patent/US11425048
- [US10979316B2 / US20200382387A1] Juniper Networks Inc., "Dynamic application SLA metric generation, distribution, and intent-based SD-WAN link selection", filed 2019-05-31. https://patents.google.com/patent/US20200382387A1/en
- [US11381474B1] Juniper Networks Inc., "WAN link selection for SD-WAN services", filed 2020-12-31. https://patents.google.com/patent/US11381474B1/en
- [US20230059537A1] Versa Networks Inc., "Path selection for data traffic within a software-defined wide area network using traffic metrics". https://patents.google.com/patent/US20230059537A1/en
- [US20220103466A1] Palo Alto Networks Inc., "Enhanced SD-WAN path quality measurement and selection". https://patents.google.com/patent/US20220103466A1/en
Note: Google Patents states assignee lists "may be inaccurate"; none of the above is a legal-status claim. Only CN106341255B and US11425048B2 were found with Cisco as assignee; no Cisco patent on the SD-WAN app-route SLA mechanism itself was located, so the Cisco mechanism is cited from Cisco's own documentation.

## Learning-based path / overlay selection
- [Botta23] A. Botta, R. Canonico, A. Navarro, G. Stanco, G. Ventre, "Scalable Reinforcement Learning for Dynamic Overlay Selection in SD-WANs," IFIP Networking 2023. https://doi.org/10.23919/IFIPNetworking57963.2023.10186399
- [Botta24] Same authors, "Adaptive overlay selection at the SD-WAN edges: A reinforcement learning approach with networked agents," Computer Networks, 2024. https://doi.org/10.1016/j.comnet.2024.110310
- [Bista26a] G. Bista, K. Singh, A. Pegatoquet, E. Moulay, "Safe Reinforcement Learning for SD-WAN Traffic Engineering via Uncertainty-Aware Neural CBFs," IEEE VTC2026-Spring. https://doi.org/10.1109/vtc2026-spring68026.2026.11757770
- [Bista26b] Same authors, "Safety-Aware Multi-Class QoS Control in SD-WAN via Ensemble-Based Neural CBFs," IFIP Networking 2026 (abstract: custom TQC agent + neural CBF safety layer, evaluated in an NS-3 SD-WAN testbed). https://doi.org/10.23919/ifipnetworking70592.2026.11579208 (PDF: https://dl.ifip.org/db/conf/networking/networking2026/1571262348.pdf)
- [Pouryousef22] S. Pouryousef, L. Gao, D. Towsley, "Robust Path Selection in Software-defined WANs using Deep Reinforcement Learning," arXiv:2212.11155. https://arxiv.org/abs/2212.11155 (traffic-engineering path-set selection; simulation on real topologies, not link measurement).
- [Pensieve] H. Mao, R. Netravali, M. Alizadeh, "Neural Adaptive Video Streaming with Pensieve," ACM SIGCOMM 2017. https://doi.org/10.1145/3098822.3098843

## Offline RL and evaluation
- [CQL] A. Kumar, A. Zhou, G. Tucker, S. Levine, "Conservative Q-Learning for Offline Reinforcement Learning," NeurIPS 2020. https://arxiv.org/abs/2006.04779
- [BCQ] S. Fujimoto, D. Meger, D. Precup, "Off-Policy Deep Reinforcement Learning without Exploration," ICML 2019. https://arxiv.org/abs/1812.02900
- [OfflineRLTutorial] S. Levine, A. Kumar, G. Tucker, J. Fu, "Offline Reinforcement Learning: Tutorial, Review, and Perspectives on Open Problems," arXiv:2005.01643. https://arxiv.org/abs/2005.01643
- [d3rlpy] T. Seno, M. Imai, "d3rlpy: An Offline Deep Reinforcement Learning Library," JMLR 23, 2022; arXiv:2111.03788. https://arxiv.org/abs/2111.03788
- [Precup00] D. Precup, R. Sutton, S. Singh, "Eligibility Traces for Off-Policy Policy Evaluation," ICML 2000 (weighted importance sampling). http://incompleteideas.net/papers/PSS-00.pdf

## Measurement datasets
- [Lumos5G] A. Narayanan et al., "Lumos5G: Mapping and Predicting Commercial mmWave 5G Throughput," ACM IMC 2020. https://doi.org/10.1145/3419394.3423629
- [Raca20] D. Raca, D. Leahy, C. J. Sreenan, J. J. Quinlan, "Beyond throughput, the next generation: a 5G dataset with channel and context metrics," ACM MMSys 2020. https://doi.org/10.1145/3339825.3394938 ; data: https://github.com/uccmisl/5Gdataset
- [WetLinks] D. Laniewski, E. Lanfer, B. Meijerink, R. van Rijswijk-Deij, N. Aschenbruck, "WetLinks: a Large-Scale Longitudinal Starlink Dataset with Contiguous Weather Data," TMA 2024. https://doi.org/10.23919/TMA62044.2024.10558998 ; https://arxiv.org/abs/2402.16448
- [Puffer] F. Y. Yan et al., "Learning in situ: a randomized experiment in video streaming," USENIX NSDI 2020. https://www.usenix.org/conference/nsdi20/presentation/yan
- [Fiandrino22] C. Fiandrino, D. Juarez Martinez-Villanueva, J. Widmer, "Uncovering 5G Performance on Public Transit Systems with an App-based Measurement Study," ACM MSWiM 2022 (IMDEA Networks; author version). https://dspace.networks.imdea.org/handle/20.500.12761/1620 . (unverified mapping) The dataset repo https://git2.networks.imdea.org/wng/5g-bus-public-transit is IMDEA's; that it accompanies this exact paper is not confirmed. Do not conflate it with Fernandez-Berrueta et al., IEEE Access 2023 (Bilbao, a different group).
- [RIPE-Atlas] RIPE NCC, RIPE Atlas. https://www.ripe.net/analyse/internet-measurements/ripe-atlas/ (data source used by scripts/ripe_atlas.py).

## Delay semantics
- ITU-T G.114 (one-way delay guidance) is the basis the repo cites for one-way SLA delay (docs/rtt_semantics_and_sla_audit.md). ITU-T G.114 "One-way transmission time" (page opened and title confirmed; the 150 ms figure itself was not read from the recommendation text, only from [Cisco-QoS]). https://www.itu.int/rec/T-REC-G.114
