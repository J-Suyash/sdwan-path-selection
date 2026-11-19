"""Continuous link trace collector (proposal Section 11.3).

Pings a fixed target every --ping-interval seconds (default 0.2) and,
when iperf3 is available, runs a --iperf-duration second throughput test
every --iperf-interval seconds (default 600). Appends rows to a CSV with
UTC timestamps.

CSV columns: ts_epoch_ms, label, kind, seq, rtt_ms, bps
  kind=ping  : one row per ping reply; rtt_ms from the reply, bps empty
  kind=iperf : one row per throughput test; rtt_ms empty. The column is
               named bps for legacy reasons but holds Mbps. Empty means
               the test failed or was cut off.
  kind=iperf_int : only with --iperf-intervals; one row per 1 s report,
               seq = interval index, bps column = Mbps, ts = test start
               + interval end (client clock)
  kind=meta  : notes (start parameters, iperf direction, stop reason)

Direction: by default iperf3 runs client to server, so the legacy result
is UPLOAD. Pass --iperf-reverse to measure DOWNLOAD (server sends, client
receives). The start meta row records the direction and every limit.

Finite-run controls (all off by default, so legacy behaviour is kept):
  --max-runtime-s        stop the whole collector after this many seconds
  --max-iperf-runs       stop after this many throughput tests
  --max-total-iperf-mb   stop starting new tests once this many MB moved
  --iperf-bytes          per-test byte target (iperf3 -n, replaces -t as
                         the stop rule; --iperf-duration then only caps
                         wall-clock via a hard kill)
  --max-iperf-failures   stop after this many consecutive failed tests

Example:
    python3 collect_traces.py --target bigguy --label broadband \
        --out traces_broadband.csv
"""

import argparse
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time


PING_RE = re.compile(
    r"icmp_seq=(?P<seq>\d+).*time=(?P<rtt>[\d.]+) ms", re.IGNORECASE
)

FAILURE_BACKOFF_S = 60


class Writer:
    """Thread-safe CSV appender."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.lock = threading.Lock()
        new_file = not os.path.exists(path) or os.path.getsize(path) == 0
        with self.lock, open(path, "a", newline="") as f:
            if new_file:
                csv.writer(f).writerow(
                    ["ts_epoch_ms", "label", "kind", "seq", "rtt_ms", "bps"]
                )

    def row(self, label: str, kind: str, seq: str = "", rtt: str = "", bps: str = "",
            ts_ms: int | None = None) -> None:
        with self.lock, open(self.path, "a", newline="") as f:
            csv.writer(f).writerow(
                [int(time.time() * 1000) if ts_ms is None else ts_ms, label, kind, seq, rtt, bps]
            )
            f.flush()


def build_iperf_cmd(iperf: str, args: argparse.Namespace) -> list[str]:
    target = args.iperf_target or args.target
    cmd = [iperf, "-c", target]
    if args.iperf_bytes:
        cmd += ["-n", str(args.iperf_bytes)]
    else:
        cmd += ["-t", str(args.iperf_duration)]
    if args.iperf_reverse:
        cmd += ["-R"]
    if args.interface:
        cmd += ["--bind-dev", args.interface]
    if args.iperf_intervals:
        cmd += ["-i", "1"]
    cmd += ["-J"]
    return cmd


def run_iperf_once(writer: Writer, args: argparse.Namespace, iperf: str) -> tuple[bool, int]:
    """Run one test. Returns (ok, bytes_received). Failures write an empty row."""
    try:
        t_start_ms = int(time.time() * 1000)
        proc = subprocess.run(
            build_iperf_cmd(iperf, args),
            capture_output=True,
            text=True,
            timeout=args.iperf_duration + 30,
        )
        if proc.returncode != 0:
            writer.row(args.label, "iperf", bps="")
            return False, 0
        data = json.loads(proc.stdout)
        recv = data["end"]["sum_received"]
        if args.iperf_intervals:
            # One row per 1 s report: seq = interval index, ts = test start + interval end.
            for i, iv in enumerate(data.get("intervals", [])):
                s_ = iv["sum"]
                writer.row(
                    args.label, "iperf_int", seq=str(i),
                    bps=f"{s_['bits_per_second'] / 1e6:.3f}",
                    ts_ms=t_start_ms + int(float(s_["end"]) * 1000),
                )
        writer.row(args.label, "iperf", bps=f"{recv['bits_per_second'] / 1e6:.3f}")
        return True, int(recv.get("bytes", 0))
    except Exception:
        writer.row(args.label, "iperf", bps="")
        return False, 0


def iperf_loop(
    writer: Writer,
    args: argparse.Namespace,
    iperf: str,
    stop: threading.Event | None = None,
) -> None:
    stop = stop or threading.Event()
    time.sleep(min(args.iperf_interval, 300))
    runs = 0
    failures = 0
    total_bytes = 0
    while not stop.is_set():
        ok, nbytes = run_iperf_once(writer, args, iperf)
        runs += 1
        total_bytes += nbytes
        failures = 0 if ok else failures + 1
        reason = None
        if args.max_iperf_runs and runs >= args.max_iperf_runs:
            reason = f"max_iperf_runs={args.max_iperf_runs}"
        elif args.max_total_iperf_mb and total_bytes >= args.max_total_iperf_mb * 1e6:
            reason = f"max_total_iperf_mb={args.max_total_iperf_mb} bytes_moved={total_bytes}"
        elif args.max_iperf_failures and failures >= args.max_iperf_failures:
            reason = f"max_iperf_failures={args.max_iperf_failures}"
        if reason:
            writer.row(args.label, "meta", bps=f"iperf stop: {reason} runs={runs}")
            stop.set()
            return
        # A failed test must not retry immediately (the legacy loop did).
        wait = max(args.iperf_interval - args.iperf_duration, FAILURE_BACKOFF_S)
        time.sleep(wait)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--ping-interval", type=float, default=0.2)
    ap.add_argument("--iperf-interval", type=int, default=600)
    ap.add_argument("--iperf-duration", type=int, default=10)
    ap.add_argument(
        "--no-iperf",
        action="store_true",
        help="disable throughput tests; ping only",
    )
    ap.add_argument(
        "--iperf-target",
        default=None,
        help="iperf3 server address; defaults to --target",
    )
    ap.add_argument(
        "--interface",
        default=None,
        help="network interface to bind (e.g. wlan0 for the phone hotspot)",
    )
    ap.add_argument(
        "--iperf-reverse",
        action="store_true",
        help="measure DOWNLOAD (iperf3 -R). Default is upload (legacy).",
    )
    ap.add_argument(
        "--iperf-intervals",
        action="store_true",
        help="also write one kind=iperf_int row per 1 s iperf3 report (Mbps, timestamped)",
    )
    ap.add_argument("--iperf-bytes", type=int, default=None,
                    help="per-test bytes (iperf3 -n); replaces -t as stop rule")
    ap.add_argument("--max-runtime-s", type=int, default=None)
    ap.add_argument("--max-iperf-runs", type=int, default=None)
    ap.add_argument("--max-total-iperf-mb", type=float, default=None)
    ap.add_argument("--max-iperf-failures", type=int, default=None)
    return ap


def build_ping_cmd(ping: str, args: argparse.Namespace) -> list[str]:
    cmd = [ping, "-n"]
    if args.interface:
        cmd += ["-I", args.interface]
    if args.max_runtime_s:
        cmd += ["-w", str(args.max_runtime_s)]
    cmd += ["-i", str(args.ping_interval), args.target]
    return cmd


def run(args: argparse.Namespace) -> None:
    ping = shutil.which("ping")
    iperf = shutil.which("iperf3")
    if not ping:
        sys.exit("ping not found")

    writer = Writer(args.out)
    writer.row(args.label, "meta", bps=f"start target={args.target} ping_interval={args.ping_interval}")
    stop = threading.Event()
    if iperf and not args.no_iperf:
        direction = "download(-R)" if args.iperf_reverse else "upload(legacy)"
        writer.row(args.label, "meta", bps=f"iperf3={iperf}")
        writer.row(
            args.label,
            "meta",
            bps=(
                f"iperf direction={direction} unit_in_bps_column=Mbps "
                f"duration={args.iperf_duration} bytes={args.iperf_bytes} "
                f"interval={args.iperf_interval} interface={args.interface} "
                f"max_runtime_s={args.max_runtime_s} max_iperf_runs={args.max_iperf_runs} "
                f"max_total_iperf_mb={args.max_total_iperf_mb} "
                f"max_iperf_failures={args.max_iperf_failures} "
                f"iperf_intervals={args.iperf_intervals}"
            ),
        )
        threading.Thread(target=iperf_loop, args=(writer, args, iperf, stop), daemon=True).start()
    else:
        writer.row(args.label, "meta", bps="iperf3 missing; ping only")

    proc = subprocess.Popen(
        build_ping_cmd(ping, args),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        bufsize=1,
    )
    assert proc.stdout is not None
    for line in proc.stdout:
        match = PING_RE.search(line)
        if match:
            writer.row(
                args.label,
                "ping",
                seq=match.group("seq"),
                rtt=match.group("rtt"),
            )
        if stop.is_set() and args.max_runtime_s is None and not args.no_iperf and (
            args.max_iperf_runs or args.max_total_iperf_mb or args.max_iperf_failures
        ):
            proc.terminate()
            break
    writer.row(args.label, "meta", bps="collector end")


def main() -> None:
    run(build_parser().parse_args())


if __name__ == "__main__":
    main()
