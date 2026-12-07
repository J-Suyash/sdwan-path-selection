# 4. Measurement Methodology (draft v0.1)

Describes what was done or is configured now. [PLANNED] marks intended practice not yet carried out.

## 4.1 Scenario and scope
Stationary indoor measurement at a fixed home location in India. Mobility is out of scope and recorded as "stationary" in every session's metadata. Findings do not transfer to mobile use without new data.

## 4.2 Links
- Link A: Jio FTTH, laptop on the router's Wi-Fi (SSID recorded per session). Public-IP ASN recorded per session (AS55836 Reliance Jio Infocomm Limited in the 2026-12-07 session).
- Link B: Jio 5G mobile, measured on a rooted Android phone with an on-device collector in Termux. USB tethering to the laptop never produced a usable interface, which is why the phone is measured on the phone itself. Consequence: phone CPU and network stack are part of the measured path, and Link B is not measured by the same host as Link A.
- Link C (limited use): Airtel mobile SIM, measured with light transfer caps because of a limited data plan.
- Third wired provider (BSNL) [PLANNED, configuration only per the N-link design].

## 4.3 Probes and endpoints
Constant endpoints and tools across sessions: ping target 1.1.1.1 at 1 Hz; HTTPS transfers against Cloudflare speed endpoints (25 MB down, 5 MB up every 300 s on the full-rate link); traceroute every 900 s. Tool versions (ping, curl, traceroute, Python) are written to session.json. Because the transfers use a single CDN endpoint, results describe the path to that endpoint and not to arbitrary destinations.

## 4.4 Isolation and session record
Methodological rules: isolated links during capture, constant endpoints and tools, high volume with variance reported, a per-session methodology record, stationary only. Isolation is checked by a background-traffic guard on non-capture interfaces (Section 3.2); sessions that exceed the threshold are flagged dirty. The guard is volume-based, so low-rate background traffic on the capture interfaces themselves is not excluded. [PLANNED: a clean/dirty audit of all published sessions, with the dirty rate in the dataset table.]

## 4.5 Evaluation protocol
- Split by session, never by random second: train on earlier nights, test on a later night [PLANNED: needs multiple paired nights; today there is one multi-link session of 2.5 minutes].
- Replay: every policy is run on the same recorded trace and scored per second (Section 3.5). Policies: always-link, lowest-RTT, sticky-RTT, SLA-threshold (our implementation, see Section 2.1 caveat), hindsight oracle, and the learned policy.
- Metrics: mean per-second reward (weighted_ux terms), SLA-violation percentage, switch count, share of time on the metered link; confidence intervals across sessions [PLANNED].
- Counterfactual limit: replay assumes a policy's choice does not change the link's behavior (the traces record each link independently) and assumes switching is instantaneous and free. Switching cost is not yet calibrated (info["switching_calibrated"] is false), so reported switch counts are not costs.
- Degradation events [PLANNED]: a counter for periods where the active link breaches its SLA while another link is within SLA, to report how much decision-relevant signal each night contains. The 2026-12-07 FTTH session (155 minutes at the time of writing) contained none under a 10-second-window rule (2 or more lost pings, or median RTT above max(1.5x baseline median, baseline + 15 ms)); the rule is ours and unvalidated.
- Reward sensitivity [PLANNED]: sweep of the weights in Section 3.4, since they are an author choice and not tuned.

## 4.6 Friend-contributed data (limitations)
Volunteer sessions on other ISPs use the reduced single-link tool (Section 3.2). They are unverified for isolation: there is no background-traffic guard, no signal metrics, no traceroute, and the host, Wi-Fi/wired setup, and time alignment are not controlled beyond the recorded labels (ISP, city, wired or Wi-Fi, plan speed). Consent is asked in the tool and recorded in the session metadata. These sessions are intended for pre-training and robustness checks only; they cannot form paired decision data because only one link is measured.

## 4.7 Limitations
1. One city, one home, stationary only; two or three operators; weeks, not seasons.
2. Link B is measured from a different host than Link A. Clock skew is recorded and not corrected.
3. The only multi-link real data so far is a 2.5-minute smoke test. No learned policy has been evaluated on real data, and no result is claimed in this draft.
4. Learning currently uses emulator-generated data from rule controllers (D1 to D3). The emulator uses a fluid queue and traces from other datasets; transfer to real behavior is untested.
5. The SLA-threshold baseline is our implementation with a 10 s hold-down and SLA values from Cisco QoS guidance; real deployments commonly use slower defaults [Cisco-BFD].
6. SLA delay is one-way and derived as RTT/2 under a symmetric-path assumption.
7. Cost is a flag for metered links, not a measured tariff.
8. Throughput is sampled every 5 minutes with capped transfers; it is not a per-second signal.
