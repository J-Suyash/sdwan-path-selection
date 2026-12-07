#!/usr/bin/env python3
"""SD-WAN phone-side capture (Termux). Same session format as the laptop
collector: capture.csv + session.json + session_summary.json per session,
written under /sdcard/sdwan/. Measures the phone's mobile-data link:
ping probes 1/s (RTT/loss/jitter), byte-capped curl down+up every
--dl-interval s with DNS/TCP/TLS/TTFB timings, per-SIM signal metrics
(RSRP/RSRQ/SINR/band) via `su -c dumpsys telephony.registry` every 60 s.
Stationary scenario; stop with Ctrl+C. Keep Termux awake: termux-wake-lock.
"""
import argparse, csv, json, os, re, statistics, subprocess, sys, threading, time
from datetime import datetime, timezone, timedelta
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))
PING_RE = re.compile(r"time=([\d.]+)\s*ms")
FIELDS = ["ts_epoch_ms", "ts_ist", "link", "path_iface", "kind", "seq",
          "rtt_ms", "status", "mbps", "bytes", "dns_ms", "conn_ms",
          "tls_ms", "ttfb_ms", "note"]

def now_ist():
    return datetime.now(IST).isoformat(timespec="seconds")

def run_cmd(cmd, timeout=15):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"

NR = re.compile(r"ssRsrp = (-?\d+) ssRsrq = (-?\d+) ssSinr = (-?\d+)")
LTE = re.compile(r"mLte=CellSignalStrengthLte: rssi=(-?\d+) rsrp=(-?\d+) rsrq=(-?\d+) rssnr=(-?\d+)")
BAND = re.compile(r"mBands = \[(\d+)\]")
OP = re.compile(r"mOperatorAlphaLong=([^,]+)")

class PhoneCollector:
    def __init__(self, args):
        self.args = args
        self.stop = threading.Event()
        self.session_id = datetime.now(IST).strftime("cap-%Y%m%d-%H%M%S")
        self.outdir = Path(args.outdir) / self.session_id
        self.outdir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.f = open(self.outdir / "capture.csv", "a", newline="")
        csv.writer(self.f).writerow(FIELDS); self.f.flush()
        rc, out, _ = run_cmd(["curl", "-s", "-4", "-m", "8", "ipinfo.io/json"], 12)
        try: info = json.loads(out)
        except Exception: info = {}
        org = (info.get("org") or "").lower()
        self.carrier = ("jio" if "jio" in org or "reliance" in org else
                        "airtel" if "airtel" in org or "bharti" in org else "unknown")
        self.role = f"{self.carrier}-mobile"
        self.ipinfo = info
        self.total_bytes = 0

    def row(self, kind, seq="", rtt="", status="ok", mbps="", nbytes="",
            dns="", conn="", tls="", ttfb="", note="", link=None):
        with self.lock:
            csv.writer(self.f).writerow(
                [int(time.time()*1000), now_ist(), link or self.role, "phone", kind,
                 seq, rtt, status, mbps, nbytes, dns, conn, tls, ttfb, note])
            self.f.flush()

    def probe_loop(self):
        seq = 0
        while not self.stop.is_set():
            seq += 1
            t0 = time.monotonic()
            rc, out, _ = run_cmd(["ping", "-c", "1", "-W", "2", self.args.target_ping], 5)
            m = PING_RE.search(out or "")
            ok = rc == 0 and m
            self.row("ping", seq=seq, rtt=f"{float(m.group(1)):.2f}" if ok else "",
                     status="ok" if ok else "loss")
            if seq % 60 == 0:
                print(f"[sdwan] {now_ist()} probes={seq} "
                      f"last_rtt={float(m.group(1)):.1f}ms" if ok else
                      f"[sdwan] {now_ist()} probes={seq} last=LOSS", flush=True)
            time.sleep(max(0.05, self.args.ping_interval - (time.monotonic()-t0)))

    W = ("%{size_download} %{time_total} %{response_code} %{time_namelookup} "
         "%{time_connect} %{time_appconnect} %{time_starttransfer}")

    def transfer_loop(self):
        seq = 0
        while not self.stop.is_set():
            seq += 1
            url = self.args.download_url.format(bytes=self.args.dl_bytes)
            t0 = time.monotonic()
            rc, out, _ = run_cmd(["curl", "-4", "-sS", "-m", str(self.args.dl_timeout),
                                  "-o", "/dev/null", "-w", self.W, url],
                                 self.args.dl_timeout + 10)
            dur = time.monotonic() - t0
            p = (out or "").split()
            got = int(float(p[0])) if len(p) >= 7 else 0
            mbps = (got*8/1e6)/dur if dur > 0 and got else 0.0
            ok = got >= self.args.dl_bytes
            self.total_bytes += got
            self.row("download", seq=seq, status="ok" if ok else ("partial" if got else "failed"),
                     mbps=f"{mbps:.2f}", nbytes=got,
                     dns=round(float(p[3])*1000,1) if len(p)>=7 else "",
                     conn=round(float(p[4])*1000,1) if len(p)>=7 else "",
                     tls=round(float(p[5])*1000,1) if len(p)>=7 else "",
                     ttfb=round(float(p[6])*1000,1) if len(p)>=7 else "",
                     note=f"http={p[2] if len(p)>=3 else ''}")
            if self.stop.is_set(): break
            t0 = time.monotonic()
            rc, out, _ = run_cmd(["bash", "-c",
                    f"dd if=/dev/zero bs=1000 count={self.args.ul_bytes//1000} 2>/dev/null | "
                    f"curl -4 -sS -m {self.args.dl_timeout} -o /dev/null -w '{self.W}' "
                    f"-H 'Content-Type: application/octet-stream' --data-binary @- "
                    f"'{self.args.upload_url}'"], self.args.dl_timeout + 10)
            dur = time.monotonic() - t0
            p = (out or "").split()
            ok = rc == 0 and len(p) >= 3 and p[2].startswith("2")
            mbps = (self.args.ul_bytes*8/1e6)/dur if dur > 0 and ok else 0.0
            if ok: self.total_bytes += self.args.ul_bytes
            self.row("upload", seq=seq, status="ok" if ok else "failed",
                     mbps=f"{mbps:.2f}", nbytes=self.args.ul_bytes if ok else 0,
                     dns=round(float(p[3])*1000,1) if len(p)>=7 else "",
                     conn=round(float(p[4])*1000,1) if len(p)>=7 else "",
                     tls=round(float(p[5])*1000,1) if len(p)>=7 else "",
                     ttfb=round(float(p[6])*1000,1) if len(p)>=7 else "",
                     note=f"http={p[2] if len(p)>=3 else ''}")
            if self.stop.wait(self.args.dl_interval): return

    def signal_loop(self):
        while not self.stop.is_set():
            rc, out, _ = run_cmd(["su", "-c", "dumpsys telephony.registry"], 20)
            if rc != 0 or not out:
                rc, out, _ = run_cmd(["dumpsys", "telephony.registry"], 20)
            for block in (out or "").split("mServiceState=")[1:]:
                ops = OP.search(block)
                op = (ops.group(1).strip().lower() if ops else "")
                car = "jio" if "jio" in op else ("airtel" if "airtel" in op else op or "unknown")
                nr, lte, band = NR.search(block), LTE.search(block), BAND.search(block)
                parts = []
                if nr: parts.append(f"rat=NR ssRsrp={nr.group(1)} ssRsrq={nr.group(2)} ssSinr={nr.group(3)}")
                elif lte: parts.append(f"rat=LTE rsrp={lte.group(2)} rsrq={lte.group(3)} rssnr={lte.group(4)}")
                if band: parts.append(f"band=n{band.group(1)}")
                if parts:
                    self.row("signal", status="ok", note=" ".join(parts),
                             link=f"{car}-mobile")
            if self.stop.wait(60): return

    def write_meta(self):
        meta = {
            "session_id": self.session_id, "started_ist": now_ist(),
            "device": run_cmd(["getprop", "ro.product.model"])[1].strip(),
            "role": self.role, "public_ip": self.ipinfo.get("ip", ""),
            "org": self.ipinfo.get("org", ""), "city": self.ipinfo.get("city", ""),
            "mobility": "stationary",
            "config": vars(self.args),
            "methodology": {
                "endpoints": f"ping {self.args.target_ping}; dl {self.args.download_url}; ul {self.args.upload_url}",
                "signal": "su -c dumpsys telephony.registry per SIM, 60 s cadence",
                "clock": "IST timestamps on the phone; laptop collector uses the same format",
                "isolation": "phone wifi must stay OFF during capture so all traffic is mobile data",
            },
        }
        (self.outdir / "session.json").write_text(json.dumps(meta, indent=1))

    def summarize(self):
        import collections
        rtts, dls, uls = collections.defaultdict(list), collections.defaultdict(list), collections.defaultdict(list)
        loss = collections.defaultdict(lambda: [0, 0])
        with open(self.outdir / "capture.csv") as f:
            for row in csv.DictReader(f):
                if row["kind"] == "ping":
                    loss[row["link"]][1] += 1
                    if row["status"] == "ok" and row["rtt_ms"]:
                        rtts[row["link"]].append(float(row["rtt_ms"]))
                    else:
                        loss[row["link"]][0] += 1
                elif row["kind"] == "download" and row["status"] == "ok" and row["mbps"]:
                    dls[row["link"]].append(float(row["mbps"]))
                elif row["kind"] == "upload" and row["status"] == "ok" and row["mbps"]:
                    uls[row["link"]].append(float(row["mbps"]))
        def st(v):
            if not v: return None
            n = len(v); mean = statistics.fmean(v)
            std = statistics.stdev(v) if n > 1 else 0.0
            return {"n": n, "mean": round(mean,2), "median": round(statistics.median(v),2),
                    "p95": round(statistics.quantiles(v, n=20)[18],2) if n >= 20 else None,
                    "std": round(std,2), "ci95": round(1.96*std/(n**0.5),2) if n > 1 else None}
        s = {"session_id": self.session_id, "ended_ist": now_ist(),
             "total_mb": round(self.total_bytes/1e6, 1), "links": {}}
        for role in set(list(rtts)+list(dls)+list(uls)+list(loss)):
            e = {}
            if rtts.get(role):
                e["rtt"] = st(rtts[role])
                v = rtts[role]
                d = [abs(b-a) for a, b in zip(v, v[1:])]
                if d: e["jitter_mean"] = round(statistics.fmean(d), 2)
            lo, tot = loss.get(role, [0, 0])
            e["loss_pct"] = round(100*lo/tot, 3) if tot else None
            if dls.get(role): e["download_mbps"] = st(dls[role])
            if uls.get(role): e["upload_mbps"] = st(uls[role])
            s["links"][role] = e
        (self.outdir / "session_summary.json").write_text(json.dumps(s, indent=1))

    def run(self):
        self.write_meta()
        self.row("event", status="info", note=f"session start; role={self.role}")
        print(f"[sdwan] capturing {self.role} -> {self.outdir}")
        print(f"[sdwan] session {self.session_id}; ping 1/s, transfers every "
              f"{self.args.dl_interval}s, signal every 60s. Ctrl+C to stop.")
        threads = [threading.Thread(target=self.probe_loop, daemon=True),
                   threading.Thread(target=self.transfer_loop, daemon=True),
                   threading.Thread(target=self.signal_loop, daemon=True)]
        for t in threads: t.start()
        deadline = time.monotonic() + self.args.max_runtime_s
        try:
            while time.monotonic() < deadline and not self.stop.is_set():
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        self.stop.set(); time.sleep(2)
        self.summarize()
        self.row("event", status="info", note="session end")
        print(f"session {self.session_id} done -> {self.outdir}")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target-ping", default="1.1.1.1")
    ap.add_argument("--download-url", default="https://speed.cloudflare.com/__down?bytes={bytes}")
    ap.add_argument("--upload-url", default="https://speed.cloudflare.com/__up")
    ap.add_argument("--ping-interval", type=float, default=1.0)
    ap.add_argument("--dl-interval", type=int, default=300)
    ap.add_argument("--dl-bytes", type=int, default=25_000_000)
    ap.add_argument("--ul-bytes", type=int, default=5_000_000)
    ap.add_argument("--dl-timeout", type=int, default=120)
    ap.add_argument("--max-runtime-s", type=int, default=12*3600)
    ap.add_argument("--outdir", default="/sdcard/sdwan")
    args = ap.parse_args()
    PhoneCollector(args).run()

if __name__ == "__main__":
    main()
