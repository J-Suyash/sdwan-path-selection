#!/usr/bin/env python3
"""Held-out trace replay + rule baselines on paired captures (stdlib only).

Replays policies over REAL captured per-second traces (data/paired/*_paired_1s.csv)
and scores each decision with the approved weighted_ux reward terms
(docs/reward_design.md): RTT + loss primary, small cost term for metered links.
Throughput is not in the per-second frame, so it is omitted (stated in output).

Policies: always:<link>, lowest_rtt (memoryless), sticky_rtt (hysteresis),
sla_threshold (Cisco-style: breach latency/loss/jitter -> switch to a link
inside SLA, with hold-down timer), oracle (upper bound, hindsight).
External (RL) policy: pass --decisions FILE.csv with columns ts_epoch_s,link.

Outputs: metrics table (stdout + results/eval_metrics.csv) and a decision-level
replay (results/replay_<session>.csv) listing every second where the named
policies disagree: the demo slide source.
"""
import argparse, csv, glob, os, statistics, sys

SLA = {"rtt": 150.0, "loss": 0.01, "jitter": 30.0}   # voice class (Cisco QoS): one-way ms, loss fraction, ms
W = {"rtt": 0.5, "loss": 0.35, "cost": 0.1}
METERED = {"airtel-mobile", "jio-mobile"}
CLIP = 3.0
LOSS_WIN_S = 30   # per-second loss is 0/1; SLA loss is a rate, so use a trailing 30 s window
OW = 0.5   # SLA delay is one-way; trace RTT is halved (symmetric-path assumption, as in env/config.py)


def load(path):
    rows = list(csv.DictReader(open(path)))
    links = sorted({k.split("__")[0] for k in rows[0] if "__rtt_ms" in k})
    frames = []
    last = {}
    from collections import deque
    win = {l: deque(maxlen=LOSS_WIN_S) for l in links}
    for r in rows:
        f = {"ts": int(r["ts_epoch_s"])}
        for l in links:
            rtt = r.get(f"{l}__rtt_ms", "")
            loss = r.get(f"{l}__loss", "")
            jit = r.get(f"{l}__jitter_ms", "")
            if loss != "":
                win[l].append(float(loss))
            prev = last.get(l)
            if rtt != "" or (loss != "" and prev):
                r_ms = float(rtt) if rtt != "" else prev[0]
                j_ms = float(jit) if jit != "" else (prev[2] if prev else 0.0)
                last[l] = (r_ms, sum(win[l]) / max(len(win[l]), 1), j_ms)
            if l in last:
                f[l] = last[l]
        frames.append(f)
    # keep only links seen in this session
    links = [l for l in links if any(l in f for f in frames)]
    frames = [f for f in frames if all(l in f for l in links)]
    return links, frames


def score(m, link):
    rtt, loss, _ = m
    s = 1.0 - W["rtt"] * min(rtt * OW / SLA["rtt"], CLIP) - W["loss"] * min(loss / SLA["loss"], CLIP)
    if link in METERED:
        s -= W["cost"]
    return s


def in_sla(m):
    return m[0] * OW <= SLA["rtt"] and m[1] <= SLA["loss"] and m[2] <= SLA["jitter"]


def run_policy(name, links, frames, holddown=10, margin=0.2):
    cur = links[0] if not name.startswith("always:") else name.split(":")[1]
    if name in ("sticky_rtt", "sla_threshold"):
        cur = "jio-ftth" if "jio-ftth" in links else links[0]
    last_sw = -10**9
    out = []
    for i, f in enumerate(frames):
        if name.startswith("always:"):
            cur = name.split(":")[1]
        elif name == "lowest_rtt":
            cur = min(links, key=lambda l: f[l][0])
        elif name == "oracle":
            cur = max(links, key=lambda l: score(f[l], l))
        elif name == "sticky_rtt":
            best = min(links, key=lambda l: f[l][0])
            if f[best][0] < f[cur][0] * (1 - margin) and f["ts"] - last_sw >= holddown:
                cur, last_sw = best, f["ts"]
        elif name == "sla_threshold":
            if not in_sla(f[cur]) and f["ts"] - last_sw >= holddown:
                cands = [l for l in links if l != cur and in_sla(f[l])]
                if cands:
                    cur, last_sw = min(cands, key=lambda l: (l in METERED, f[l][0])), f["ts"]
        out.append(cur)
    return out


def metrics(links, frames, decisions):
    sc = [score(f[d], d) for f, d in zip(frames, decisions)]
    viol = [0 if in_sla(f[d]) else 1 for f, d in zip(frames, decisions)]
    sw = sum(1 for a, b in zip(decisions, decisions[1:]) if a != b)
    metered = sum(1 for d in decisions if d in METERED) / len(decisions)
    return {"n_s": len(decisions), "mean_reward": statistics.fmean(sc),
            "sla_viol_pct": 100 * statistics.fmean(viol), "switches": sw,
            "metered_pct": 100 * metered}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--paired-dir", default="data/paired")
    ap.add_argument("--sessions", help="comma list of session ids (held-out set); default all")
    ap.add_argument("--min-seconds", type=int, default=60)
    ap.add_argument("--decisions", help="external policy decisions CSV (ts_epoch_s,link), named 'rl'")
    ap.add_argument("--out", default="results")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    files = sorted(glob.glob(os.path.join(a.paired_dir, "*_paired_1s.csv")))
    want = set(a.sessions.split(",")) if a.sessions else None
    ext = {}
    if a.decisions:
        ext = {int(r["ts_epoch_s"]): r["link"] for r in csv.DictReader(open(a.decisions))}
    table = []
    for p in files:
        sid = os.path.basename(p).replace("_paired_1s.csv", "")
        if want and sid not in want:
            continue
        links, frames = load(p)
        if len(frames) < a.min_seconds or len(links) < 2:
            print(f"skip {sid}: {len(frames)}s, links={links} (need >=2 links, >={a.min_seconds}s)")
            continue
        pols = [f"always:{l}" for l in links] + ["lowest_rtt", "sticky_rtt", "sla_threshold", "oracle"]
        dec = {n: run_policy(n, links, frames) for n in pols}
        if ext:
            dec["rl"] = [ext.get(f["ts"], dec["sla_threshold"][i]) for i, f in enumerate(frames)]
        for n, d in dec.items():
            table.append({"session": sid, "policy": n, **metrics(links, frames, d)})
        ref = "rl" if "rl" in dec else "sticky_rtt"
        with open(os.path.join(a.out, f"replay_{sid}.csv"), "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["ts_epoch_s", "sla_threshold", ref] + [f"{l}_rtt_ms" for l in links] + ["note"])
            for i, f in enumerate(frames):
                if dec["sla_threshold"][i] != dec[ref][i]:
                    w.writerow([f["ts"], dec["sla_threshold"][i], dec[ref][i]] + [f[l][0] for l in links] + ["disagree"])
    if not table:
        print("no usable sessions (need multi-link paired sessions)"); return 0
    cols = ["session", "policy", "n_s", "mean_reward", "sla_viol_pct", "switches", "metered_pct"]
    with open(os.path.join(a.out, "eval_metrics.csv"), "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols); w.writeheader(); w.writerows(table)
    for r in table:
        print(f"{r['session']:22} {r['policy']:22} n={r['n_s']:6} R={r['mean_reward']:+.3f} viol={r['sla_viol_pct']:5.1f}% sw={r['switches']:4} metered={r['metered_pct']:5.1f}%")
    print("note: throughput term omitted (not in per-second frame)")


if __name__ == "__main__":
    sys.exit(main())
