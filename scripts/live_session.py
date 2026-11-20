#!/usr/bin/env python3
"""Live dual-link session runner (L1): bounded per-flow link selection.

Runs a fixed schedule of bounded download test flows. For each NEW flow a
strategy selects the link; only this process's own socket is bound to the
chosen interface (curl --interface / SO_BINDTODEVICE). No routing, firewall
or system state is changed. Existing flows are never migrated.

Strategies (L1 baselines, no trained model):
  fixed:<label>   always use this link label (e.g. fixed:bb)
  alternate       round-robin across links in declaration order
  lowest-rtt      link with the lowest mean recent ping RTT, read from a
                  collect_traces.py telemetry CSV (--telemetry-csv); when no
                  telemetry is available the flow is recorded as an explicit
                  strategy_unavailable failure, never silently rerouted.

Safety:
  - Structural byte cap: the schedule is fixed in advance, so planned bytes
    are known exactly; the runner also refuses to start a flow that would
    exceed --max-total-mb and counts ACTUAL received bytes in its ledger.
  - Wall-clock deadline (--max-runtime-s), consecutive-failure stop
    (--max-flow-failures), per-flow timeout, process-group kill on cancel.
  - Every outcome is recorded, including failures and partial transfers;
    nothing is dropped or retried implicitly.
  - The interleaved schedule is deterministic given --seed and recorded in
    the session metadata. Interleaving reduces temporal confounding between
    strategies; it does not eliminate it.

Scope: a single-class bulk download task on two links. This is narrower
than the multi-class SD-WAN environment; results are per-task evidence on
the two real links at the session's times, not general capacity claims.

Outputs:
  <out>.flows.csv    one row per flow attempt (all statuses)
  <out>.session.json schedule, params, ledger, stop reason, counts
"""

import argparse
import csv
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = str(Path(__file__).resolve().parents[1])
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

FLOW_FIELDS = [
    "ts_epoch_ms", "flow_idx", "strategy", "link_label", "link_dev",
    "requested_bytes", "status", "bytes_received", "duration_s",
    "goodput_mbps", "http_code", "error", "ledger_bytes", "propensity",
]

DEFAULT_URL = "https://speed.cloudflare.com/__down?bytes={bytes}"


@dataclass
class FlowResult:
    status: str  # "ok" | "partial" | "failed"
    bytes_received: int
    duration_s: float
    http_code: str = ""
    error: str = ""


def build_curl_cmd(url: str, dev: str, nbytes: int, timeout_s: int) -> list:
    """Byte-exact at RECEIVE, not only by schedule: an HTTP Range request
    caps the response body at nbytes (206), and --max-filesize aborts any
    larger 200 response (curl rc 63) if a server ignores ranges."""
    return [
        "curl", "-4", "-sS", "--interface", dev,
        "--max-time", str(timeout_s),
        "--range", f"0-{nbytes - 1}",
        "--max-filesize", str(nbytes),
        "-o", os.devnull,
        "-w", "%{size_download} %{time_total} %{response_code}",
        url,
    ]


class CurlTransport:
    """Real transport: one byte-exact download bound to one interface."""

    def __init__(self, url_template: str = DEFAULT_URL, timeout_s: int = 60,
                 popen=subprocess.Popen):
        self.url_template = url_template
        self.timeout_s = timeout_s
        self.popen = popen

    def run(self, dev: str, nbytes: int) -> FlowResult:
        url = self.url_template.format(bytes=nbytes)
        cmd = build_curl_cmd(url, dev, nbytes, self.timeout_s)
        started = time.monotonic()
        proc = self.popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, start_new_session=True,
        )
        try:
            out, err = proc.communicate(timeout=self.timeout_s + 15)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, 9)
            except (ProcessLookupError, PermissionError):
                pass
            proc.wait()
            return FlowResult("failed", 0, time.monotonic() - started,
                              error="timeout")
        duration = time.monotonic() - started
        parts = (out or "").split()
        size = int(parts[0]) if len(parts) >= 1 and parts[0].isdigit() else 0
        code = parts[2] if len(parts) >= 3 else ""
        if proc.returncode != 0:
            detail = (err or "").strip().splitlines()
            return FlowResult("failed", size, duration, http_code=code,
                              error=f"curl_rc_{proc.returncode}"
                                    + (f": {detail[-1][:120]}" if detail else ""))
        if code not in ("200", "206"):
            return FlowResult("failed", size, duration, http_code=code,
                              error=f"http_{code}")
        if size != nbytes:
            return FlowResult("partial", size, duration, http_code=code,
                              error=f"size_mismatch:{size}!={nbytes}")
        return FlowResult("ok", size, duration, http_code=code)


def build_schedule(strategies, flows_per_strategy, seed, mode="interleaved"):
    """Flow-to-strategy plan.

    interleaved: deterministic rotation, each strategy equally often. Its
    conditional assignment probability is degenerate (1.0 at each
    position), so it does NOT establish support/propensities for offline
    learning; it is for descriptive baseline comparison only.
    random: seeded uniform draw per flow; the propensity (1/len) is logged
    per row. Counts per strategy are not guaranteed equal.
    """
    total = flows_per_strategy * len(strategies)
    if mode == "random":
        import random

        rng = random.Random(seed)
        return [rng.choice(strategies) for _ in range(total)]
    return [strategies[(seed + i) % len(strategies)] for i in range(total)]


def lowest_rtt_label(telemetry_paths, links, window_s, now_ms):
    """Mean ping RTT per link over the trailing window; lowest wins.

    Telemetry is a collect_traces.py CSV (ts_epoch_ms,label,kind,...,rtt_ms).
    Returns None when no link has a sample in the window.
    """
    sums = {label: 0.0 for label in links}
    counts = {label: 0 for label in links}
    cutoff = now_ms - int(window_s * 1000)
    for telemetry_path in str(telemetry_paths).split(","):
        try:
            f = open(telemetry_path.strip(), newline="")
        except OSError:
            continue
        with f:
            for row in csv.DictReader(f):
                if row.get("kind") != "ping":
                    continue
                label = row.get("label")
                if label not in links:
                    continue
                try:
                    ts = int(row["ts_epoch_ms"])
                    rtt = float(row["rtt_ms"])
                except (KeyError, TypeError, ValueError):
                    continue
                if ts >= cutoff:
                    sums[label] += rtt
                    counts[label] += 1
    best, best_mean = None, None
    for label in links:
        if counts[label] == 0:
            continue
        mean = sums[label] / counts[label]
        if best_mean is None or mean < best_mean:
            best, best_mean = label, mean
    return best


def resolve_link(strategy, link_order, state, telemetry_path,
                 telemetry_window_s, now_ms):
    if strategy.startswith("fixed:"):
        label = strategy.split(":", 1)[1]
        return label if label in link_order else None
    if strategy == "alternate":
        label = link_order[state["alternate_idx"] % len(link_order)]
        state["alternate_idx"] += 1
        return label
    if strategy == "lowest-rtt":
        if not telemetry_path:
            return None
        return lowest_rtt_label(telemetry_path, link_order,
                                telemetry_window_s, now_ms)
    return None


def read_counters(links):
    """Per-interface cumulative byte counters (grounded interface-level usage).
    
    Deltas include ALL traffic on each interface, not just this session,
    and may miss lower-layer overhead below the interface counters, so
    they are not a literal total wire bound and not an isolated
    per-session measure.
    """
    out = {}
    for label, dev in links.items():
        try:
            rx = int(open(f"/sys/class/net/{dev}/statistics/rx_bytes").read())
            tx = int(open(f"/sys/class/net/{dev}/statistics/tx_bytes").read())
            out[label] = {"rx_bytes": rx, "tx_bytes": tx}
        except (OSError, ValueError):
            out[label] = None
    return out


def check_link_up(dev):
    """Read-only preflight: the interface has an IPv4 address."""
    out = subprocess.run(
        ["ip", "-4", "addr", "show", "dev", dev],
        capture_output=True, text=True, timeout=10,
    )
    return "inet " in out.stdout


def run_session(args, transport, clock=time.monotonic, sleep=time.sleep,
                now_ms=lambda: int(time.time() * 1000),
                preflight=check_link_up, counter_reader=read_counters):
    links = {}
    for pair in args.links.split(","):
        label, dev = pair.split("=", 1)
        links[label.strip()] = dev.strip()
    link_order = list(links.keys())

    schedule = build_schedule(args.strategies, args.flows_per_strategy,
                              args.seed, mode=args.assignment)
    structural_bytes = len(schedule) * args.bytes_per_flow
    cap_bytes = (int(args.max_total_mb * 1e6) if args.max_total_mb
                 else structural_bytes)
    cap_bytes = min(cap_bytes, structural_bytes)

    flows_path = args.out + ".flows.csv"
    propensity = (round(1.0 / len(args.strategies), 6)
                  if args.assignment == "random" else None)
    session = {
        "seed": args.seed,
        "strategies": args.strategies,
        "schedule": schedule,
        "assignment": {
            "mode": args.assignment,
            "propensity_per_flow": propensity,
            "note": ("uniform seeded randomization; per-row propensity "
                     "logged" if args.assignment == "random" else
                     "deterministic rotation; conditional assignment "
                     "probability degenerate, offline-learning support "
                     "not established"),
        },
        "links": links,
        "bytes_per_flow": args.bytes_per_flow,
        "planned_flows": len(schedule),
        "structural_bytes": structural_bytes,
        "cap_bytes": cap_bytes,
        "url_template": getattr(transport, "url_template", None),
        "telemetry_csv": args.telemetry_csv,
        "scope": "single-class bulk download task, two links, "
                 "per-new-flow selection only; no migration of existing "
                 "flows; no system/network configuration changes",
    }

    if args.dry_run:
        session["stop_reason"] = "dry_run"
        session["flows_attempted"] = 0
        session["ledger_bytes"] = 0
        session["counts"] = {}
        _write_session(args.out + ".session.json", session)
        return session

    for label, dev in links.items():
        if not preflight(dev):
            session["stop_reason"] = f"preflight_failed:{label}:{dev}"
            session["flows_attempted"] = 0
            session["ledger_bytes"] = 0
            session["counts"] = {}
            _write_session(args.out + ".session.json", session)
            return session

    counters_start = counter_reader(links)
    deadline = clock() + args.max_runtime_s
    ledger = 0
    attempted = 0
    consec_fail = 0
    stop_reason = "completed"
    state = {"alternate_idx": 0}
    counts = {}

    with open(flows_path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FLOW_FIELDS)
        writer.writeheader()
        for i, strategy in enumerate(schedule):
            if clock() >= deadline:
                stop_reason = "deadline"
                break
            if ledger + args.bytes_per_flow > cap_bytes:
                stop_reason = "byte_cap"
                break
            label = resolve_link(strategy, link_order, state,
                                 args.telemetry_csv, args.telemetry_window_s,
                                 now_ms())
            if label is None:
                row = _row(i, strategy, "", "", args.bytes_per_flow,
                           FlowResult("failed", 0, 0.0,
                                      error="strategy_unavailable"),
                           ledger, now_ms(), propensity)
                consec_fail += 1
            else:
                result = transport.run(links[label], args.bytes_per_flow)
                ledger += result.bytes_received
                row = _row(i, strategy, label, links[label],
                           args.bytes_per_flow, result, ledger, now_ms(),
                           propensity)
                consec_fail = 0 if result.status == "ok" else consec_fail + 1
            writer.writerow(row)
            f.flush()
            attempted += 1
            key = f"{strategy}:{row['status']}"
            counts[key] = counts.get(key, 0) + 1
            if consec_fail >= args.max_flow_failures:
                stop_reason = "consecutive_flow_failures"
                break
            if i < len(schedule) - 1:
                sleep(args.inter_flow_gap_s)

    counters_end = counter_reader(links)
    wire = {}
    for label in links:
        s, e = counters_start.get(label), counters_end.get(label)
        if s and e:
            wire[label] = {
                "rx_bytes": e["rx_bytes"] - s["rx_bytes"],
                "tx_bytes": e["tx_bytes"] - s["tx_bytes"],
                "note": "all interface traffic in window, not isolated "
                        "to session flows; may miss lower-layer overhead; "
                        "not a literal total wire bound",
            }
        else:
            wire[label] = None
    session.update({
        "stop_reason": stop_reason,
        "flows_attempted": attempted,
        "ledger_bytes": ledger,
        "ledger_note": "HTTP payload bytes received by session flows; "
                       "interface counter deltas in wire_bytes include all "
                       "traffic on the interface and may miss lower-layer "
                       "overhead; not a literal total wire bound; session "
                       "payload is the byte ledger",
        "wire_bytes": wire,
        "counts": counts,
    })
    _write_session(args.out + ".session.json", session)
    return session


def _row(i, strategy, label, dev, nbytes, res: FlowResult, ledger, ts_ms,
         propensity=None):
    goodput = (res.bytes_received * 8.0 / 1e6 / res.duration_s
               if res.duration_s > 0 and res.bytes_received > 0 else 0.0)
    return {
        "ts_epoch_ms": ts_ms,
        "flow_idx": i,
        "strategy": strategy,
        "link_label": label,
        "link_dev": dev,
        "requested_bytes": nbytes,
        "status": res.status,
        "bytes_received": res.bytes_received,
        "duration_s": round(res.duration_s, 3),
        "goodput_mbps": round(goodput, 3),
        "http_code": res.http_code,
        "error": res.error,
        "ledger_bytes": ledger,
        "propensity": ("" if propensity is None else propensity),
    }


def _write_session(path, session):
    with open(path, "w") as f:
        json.dump(session, f, indent=1)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", required=True,
                    help="output prefix; writes <out>.flows.csv/.session.json")
    ap.add_argument("--links", default="bb=wlan0,five_g=enp0s20f0u1",
                    help="comma-separated label=device pairs")
    ap.add_argument("--strategies", nargs="+",
                    default=["fixed:bb", "fixed:five_g", "alternate",
                             "lowest-rtt"])
    ap.add_argument("--flows-per-strategy", type=int, default=8)
    ap.add_argument("--bytes-per-flow", type=int, default=10_000_000)
    ap.add_argument("--url-template", default=DEFAULT_URL)
    ap.add_argument("--telemetry-csv", default=None,
                    help="comma-separated collect_traces.py ping CSVs "
                    "for lowest-rtt")
    ap.add_argument("--telemetry-window-s", type=float, default=30.0)
    ap.add_argument("--seed", type=int, default=20261120)
    ap.add_argument("--assignment", choices=["interleaved", "random"],
                    default="interleaved",
                    help="interleaved: deterministic balanced rotation "
                    "(descriptive comparison only); random: seeded uniform "
                    "draw with per-row propensities logged")
    ap.add_argument("--inter-flow-gap-s", type=float, default=30.0)
    ap.add_argument("--flow-timeout-s", type=int, default=60)
    ap.add_argument("--max-runtime-s", type=int, default=2400)
    ap.add_argument("--max-total-mb", type=float, default=None,
                    help="aggregate cap; defaults to the structural schedule "
                         "size and can only tighten it")
    ap.add_argument("--max-flow-failures", type=int, default=3)
    ap.add_argument("--dry-run", action="store_true",
                    help="write the plan and exit without traffic")
    args = ap.parse_args()

    transport = CurlTransport(args.url_template, args.flow_timeout_s)
    session = run_session(args, transport)
    print(json.dumps({k: session[k] for k in
                      ("stop_reason", "flows_attempted", "ledger_bytes",
                       "counts")}, indent=1))


if __name__ == "__main__":
    main()
