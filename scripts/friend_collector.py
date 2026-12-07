#!/usr/bin/env python3
"""SD-WAN research: friend-edition single-link collector (stdlib only).

Measures ONE internet connection from your PC: 1 ping/second to 1.1.1.1 plus a
small download test every 10 minutes. Runs only inside a daily time window
(default 18:00-24:00 local). Writes CSV + metadata to ~/sdwan_capture/.
Sends nothing anywhere. You send the folder zip to the project owner.
Collected: timestamps, ping RTT/loss, download speed, your ISP/city labels
you type below, public IP's ISP name (from ipinfo.io, IP itself NOT stored).
"""
import argparse, csv, json, os, platform, re, subprocess, sys, time, urllib.request
from datetime import datetime, timedelta

OUT = os.path.expanduser("~/sdwan_capture")
DL_URL = "https://speed.cloudflare.com/__down?bytes={}"


def ask(label, default=""):
    v = input(f"{label}{' [' + default + ']' if default else ''}: ").strip()
    return v or default


def ping_once(target):
    win = platform.system() == "Windows"
    cmd = ["ping", "-n", "1", "-w", "2000", target] if win else (
        ["ping", "-c", "1", "-W", "2", target] if platform.system() != "Darwin"
        else ["ping", "-c", "1", "-t", "2", target])
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return None
    m = re.search(r"time[=<]\s*([\d.]+)\s*ms", out)
    return float(m.group(1)) if m else None


def download_test(mb):
    t0 = time.time(); n = 0
    try:
        with urllib.request.urlopen(DL_URL.format(mb * 1_000_000), timeout=30) as r:
            while True:
                b = r.read(65536)
                if not b:
                    break
                n += len(b)
    except Exception:
        pass
    dt = max(time.time() - t0, 1e-3)
    return n, round(n * 8 / dt / 1e6, 2)


def in_window(now, start_h, end_h):
    return start_h <= now.hour < end_h


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start-hour", type=int, default=18)
    ap.add_argument("--end-hour", type=int, default=24)
    ap.add_argument("--target", default="1.1.1.1")
    ap.add_argument("--dl-mb", type=int, default=5)
    ap.add_argument("--dl-every-s", type=int, default=600)
    ap.add_argument("--now", action="store_true", help="ignore window, run until Ctrl+C")
    ap.add_argument("--setup", action="store_true", help="ask the one-time questions and exit")
    ap.add_argument("--exit-at-end", action="store_true", help="exit when the window ends (used by the scheduled task)")
    a = ap.parse_args()
    import socket
    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", 47631))   # single instance guard
    except OSError:
        print("Already running."); return
    os.makedirs(OUT, exist_ok=True)
    cfg_path = os.path.join(OUT, "contributor.json")
    if os.path.exists(cfg_path):
        c = json.load(open(cfg_path))
    else:
        if not sys.stdin or not sys.stdin.isatty():
            return
        print("One-time setup (stored only in ~/sdwan_capture/contributor.json):")
        c = {"contributor": ask("Your first name"),
             "isp": ask("ISP name (e.g. Excitel)"),
             "city": ask("City / area"),
             "connection": ask("Wired or WiFi? (wired/wifi)", "wifi"),
             "plan_mbps": ask("Plan speed in Mbps (if known)"),
             "consent": ask("OK to use this data in a university research project? (yes/no)", "yes")}
        if c["consent"].lower() != "yes":
            print("No consent, exiting."); return
        json.dump(c, open(cfg_path, "w"), indent=1)
    if a.setup:
        print("Setup saved."); return
    if not os.path.exists(cfg_path):
        print("Run setup first: python friend_collector.py --setup"); return
    isp_seen = ""
    try:
        j = json.load(urllib.request.urlopen("https://ipinfo.io/json", timeout=8))
        isp_seen = j.get("org", "")
    except Exception:
        pass
    print(f"Window {a.start_hour}:00-{a.end_hour % 24 or 24}:00 local. Leave this open (Ctrl+C to stop).")
    session = None
    try:
        while True:
            now = datetime.now()
            if not a.now and not in_window(now, a.start_hour, a.end_hour):
                if session:
                    session[0].close(); session = None
                    print("Window ended; waiting for tomorrow.")
                if a.exit_at_end:
                    return
                time.sleep(30); continue
            if session is None:
                sid = now.strftime("friend-%Y%m%d-%H%M%S")
                f = open(os.path.join(OUT, sid + "_ping.csv"), "w", newline="")
                w = csv.writer(f); w.writerow(["ts_epoch_s", "ts_local", "rtt_ms", "lost"])
                json.dump({**c, "session": sid, "isp_seen_by_ipinfo": isp_seen,
                           "os": platform.platform(), "target": a.target,
                           "mobility": "stationary", "start_local": now.isoformat(),
                           "tool": "friend_collector v1"},
                          open(os.path.join(OUT, sid + "_meta.json"), "w"), indent=1)
                dl = open(os.path.join(OUT, sid + "_dl.csv"), "w", newline="")
                dw = csv.writer(dl); dw.writerow(["ts_epoch_s", "bytes", "mbps"])
                session = (f, w, dl, dw, time.time() - a.dl_every_s + 30)
                print("Capturing:", sid)
            f, w, dl, dw, last_dl = session
            t0 = time.time()
            r = ping_once(a.target)
            w.writerow([int(t0), datetime.now().isoformat(timespec="seconds"), r if r is not None else "", 0 if r is not None else 1])
            f.flush()
            if t0 - last_dl >= a.dl_every_s:
                n, mbps = download_test(a.dl_mb)
                dw.writerow([int(t0), n, mbps]); dl.flush()
                session = (f, w, dl, dw, t0)
            time.sleep(max(0.05, 1.0 - (time.time() - t0)))
    except KeyboardInterrupt:
        print("\nStopped. Zip the folder", OUT, "and send it.")


if __name__ == "__main__":
    main()
