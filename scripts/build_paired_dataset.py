#!/usr/bin/env python3
"""Build paired per-second link datasets from SD-WAN capture sessions.

Reads session dirs (capture.csv + session.json, from the laptop or phone
collector), and emits, per session:
  <session>_paired_1s.csv  - one row per second; per-link columns:
      <link>__rtt_ms, <link>__loss (0/1), <link>__jitter_ms,
      <link>__rsrp_dbm, <link>__rsrq_db, <link>__sinr_db, <link>__band
      (signal columns forward-filled up to 120 s, they sample every 60 s)
  <session>_events.csv     - sparse events: downloads, uploads (with
      DNS/TCP/TLS/TTFB timings), traceroutes, path changes, notes
  <session>_meta.json      - merged metadata (session.json + row stats)
And a global index.csv across all processed sessions.

Alignment: both collectors stamp rows with epoch ms AND IST; alignment is
on epoch seconds. Phone/laptop NTP skew is recorded (not corrected) via
session start times.
Raw capture.csv files are never modified.
"""
import argparse, csv, json, re, statistics, sys
from pathlib import Path

SIGNAL_RES = [
    ("rsrp", re.compile(r"(?:ssRsrp|rsrp)=(-?\d+)")),
    ("rsrq", re.compile(r"(?:ssRsrq|rsrq)=(-?\d+)")),
    ("sinr", re.compile(r"(?:ssSinr|rssnr)=(-?\d+)")),
    ("band", re.compile(r"band=n(\d+)")),
]
BAD = {"2147483647"}  # android "unknown" sentinel

def parse_signal(note):
    out = {}
    for name, rx in SIGNAL_RES:
        m = rx.search(note or "")
        if m and m.group(1) not in BAD:
            out[name] = int(m.group(1))
    return out

def load_session(sdir: Path):
    csvp = sdir / "capture.csv"
    if not csvp.exists():
        return None
    rows = []
    with open(csvp) as f:
        for r in csv.DictReader(f):
            rows.append(r)
    meta = {}
    mp = sdir / "session.json"
    if mp.exists():
        try:
            meta = json.loads(mp.read_text())
        except Exception:
            pass
    return rows, meta

def build(sdir: Path, outdir: Path):
    loaded = load_session(sdir)
    if not loaded:
        return None
    rows, meta = loaded
    links = sorted({r["link"] for r in rows if r["link"]})
    if not links:
        return None

    per_sec = {}   # epoch_s -> link -> dict
    events = []
    for r in rows:
        link, kind = r["link"], r["kind"]
        try:
            sec = int(r["ts_epoch_ms"]) // 1000
        except Exception:
            continue
        if kind == "ping" and link:
            d = per_sec.setdefault(sec, {}).setdefault(link, {})
            if r["status"] == "ok" and r["rtt_ms"]:
                d["rtt"] = float(r["rtt_ms"])
                d["loss"] = 0
            else:
                d["loss"] = 1
        elif kind == "signal" and link:
            sig = parse_signal(r["note"])
            if sig:
                d = per_sec.setdefault(sec, {}).setdefault(link, {})
                d["signal"] = sig
        elif kind in ("download", "upload", "traceroute", "event"):
            events.append(r)

    if not per_sec:
        return None

    # per-second jitter per link: |rtt_t - rtt_{t-1}|
    secs = sorted(per_sec)
    prev_rtt = {}
    for sec in secs:
        for link, d in per_sec[sec].items():
            if "rtt" in d and link in prev_rtt:
                d["jitter"] = abs(d["rtt"] - prev_rtt[link])
            if "rtt" in d:
                prev_rtt[link] = d["rtt"]

    # forward-fill signal up to 120 s
    last_sig = {}
    for sec in secs:
        for link in links:
            d = per_sec[sec].setdefault(link, {})
            if "signal" in d:
                last_sig[link] = (sec, d["signal"])
            elif link in last_sig and sec - last_sig[link][0] <= 120:
                d["signal"] = last_sig[link][1]

    cols = ["ts_epoch_s", "ts_ist"]
    for link in links:
        cols += [f"{link}__rtt_ms", f"{link}__loss", f"{link}__jitter_ms",
                 f"{link}__rsrp_dbm", f"{link}__rsrq_db", f"{link}__sinr_db",
                 f"{link}__band"]
    from datetime import datetime, timezone, timedelta
    IST = timezone(timedelta(hours=5, minutes=30))
    outp = outdir / f"{sdir.name}_paired_1s.csv"
    with open(outp, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for sec in secs:
            row = [sec, datetime.fromtimestamp(sec, IST).isoformat(timespec="seconds")]
            for link in links:
                d = per_sec[sec].get(link, {})
                sig = d.get("signal", {})
                row += [d.get("rtt", ""), d.get("loss", ""),
                        round(d["jitter"], 2) if "jitter" in d else "",
                        sig.get("rsrp", ""), sig.get("rsrq", ""),
                        sig.get("sinr", ""), sig.get("band", "")]
            w.writerow(row)

    evp = outdir / f"{sdir.name}_events.csv"
    if events:
        with open(evp, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(events[0].keys()))
            w.writeheader()
            w.writerows(events)

    # row stats for meta
    n_ping = sum(1 for r in rows if r["kind"] == "ping")
    n_loss = sum(1 for r in rows if r["kind"] == "ping" and r["status"] != "ok")
    meta_out = {
        "session_id": sdir.name,
        "links": links,
        "seconds_covered": len(secs),
        "span_min": round((secs[-1] - secs[0]) / 60, 1) if len(secs) > 1 else 0,
        "ping_rows": n_ping,
        "loss_rows": n_loss,
        "event_rows": len(events),
        "source": meta,
    }
    (outdir / f"{sdir.name}_meta.json").write_text(json.dumps(meta_out, indent=1))
    return meta_out

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--captures-root",
                    default=str(Path.home() / "Projects" / "Major Project" / "data" / "captures"))
    ap.add_argument("--out", default=str(Path.home() / "Projects" / "Major Project" / "data" / "paired"))
    ap.add_argument("--sessions", nargs="*", default=None,
                    help="session dir names to build (default: all with capture.csv)")
    args = ap.parse_args()
    root, outdir = Path(args.captures_root), Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)
    sessions = [root / s for s in args.sessions] if args.sessions else \
        sorted(d for d in root.iterdir() if d.is_dir() and (d / "capture.csv").exists())
    index = []
    for sdir in sessions:
        res = build(sdir, outdir)
        if res:
            index.append(res)
            print(f"built {sdir.name}: {res['seconds_covered']}s, "
                  f"links={','.join(res['links'])}, pings={res['ping_rows']}")
    with open(outdir / "index.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["session_id", "links", "seconds_covered",
                                          "span_min", "ping_rows", "loss_rows",
                                          "event_rows"])
        w.writeheader()
        for r in index:
            w.writerow({k: (",".join(v) if isinstance(v, list) else v)
                        for k, v in r.items() if k != "source"})
    print(f"index: {len(index)} sessions -> {outdir}")

if __name__ == "__main__":
    main()
