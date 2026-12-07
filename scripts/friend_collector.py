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


HOST = "speed.cloudflare.com"


def transfer(direction, mb):
    """Timed HTTPS transfer over raw sockets: DNS, TCP, TLS, TTFB, Mbps. Never raises."""
    import socket, ssl
    r = {"dns_ms": "", "tcp_ms": "", "tls_ms": "", "ttfb_ms": "", "bytes": 0, "mbps": "", "ok": 0}
    nbytes = mb * 1_000_000
    try:
        t = time.time(); ip = socket.getaddrinfo(HOST, 443, socket.AF_INET)[0][4][0]
        r["dns_ms"] = round((time.time() - t) * 1000, 1)
        t = time.time(); sk = socket.create_connection((ip, 443), timeout=15)
        r["tcp_ms"] = round((time.time() - t) * 1000, 1)
        t = time.time(); sk = ssl.create_default_context().wrap_socket(sk, server_hostname=HOST)
        r["tls_ms"] = round((time.time() - t) * 1000, 1)
        sk.settimeout(30)
        t0 = time.time()
        if direction == "down":
            sk.sendall(f"GET /__down?bytes={nbytes} HTTP/1.1\r\nHost: {HOST}\r\nConnection: close\r\nUser-Agent: sdwan-friend\r\n\r\n".encode())
            first = sk.recv(65536)
            r["ttfb_ms"] = round((time.time() - t0) * 1000, 1)
            n = len(first.split(b"\r\n\r\n", 1)[-1])
            while True:
                b = sk.recv(262144)
                if not b:
                    break
                n += len(b)
            r["bytes"] = n
        else:
            sk.sendall(f"POST /__up HTTP/1.1\r\nHost: {HOST}\r\nConnection: close\r\nContent-Length: {nbytes}\r\nContent-Type: application/octet-stream\r\nUser-Agent: sdwan-friend\r\n\r\n".encode())
            chunk = b"\0" * 65536; sent = 0
            while sent < nbytes:
                m = min(len(chunk), nbytes - sent)
                sk.sendall(chunk[:m]); sent += m
            first = sk.recv(4096)
            r["ttfb_ms"] = round((time.time() - t0) * 1000, 1)
            r["bytes"] = sent
        dt = max(time.time() - t0, 1e-3)
        r["mbps"] = round(r["bytes"] * 8 / dt / 1e6, 2)
        r["ok"] = 1 if r["bytes"] > 0 else 0
        sk.close()
    except Exception:
        pass
    return r


def in_window(now, start_h, end_h):
    return start_h <= now.hour < end_h


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start-hour", type=int, default=18)
    ap.add_argument("--end-hour", type=int, default=24)
    ap.add_argument("--target", default="1.1.1.1")
    ap.add_argument("--dl-mb", type=int, default=10)
    ap.add_argument("--ul-mb", type=int, default=5)
    ap.add_argument("--dl-every-s", type=int, default=300)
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
                           "tool": "friend_collector v2"},
                          open(os.path.join(OUT, sid + "_meta.json"), "w"), indent=1)
                dl = open(os.path.join(OUT, sid + "_transfers.csv"), "w", newline="")
                dw = csv.writer(dl); dw.writerow(["ts_epoch_s", "direction", "bytes", "mbps", "dns_ms", "tcp_ms", "tls_ms", "ttfb_ms", "ok"])
                session = (f, w, dl, dw, time.time() - a.dl_every_s + 30)
                print("Capturing:", sid)
            f, w, dl, dw, last_dl = session
            t0 = time.time()
            r = ping_once(a.target)
            w.writerow([int(t0), datetime.now().isoformat(timespec="seconds"), r if r is not None else "", 0 if r is not None else 1])
            f.flush()
            if t0 - last_dl >= a.dl_every_s:
                for d, mb in (("down", a.dl_mb), ("up", a.ul_mb)):
                    x = transfer(d, mb)
                    dw.writerow([int(time.time()), d, x["bytes"], x["mbps"], x["dns_ms"], x["tcp_ms"], x["tls_ms"], x["ttfb_ms"], x["ok"]]); dl.flush()
                session = (f, w, dl, dw, t0)
            time.sleep(max(0.05, 1.0 - (time.time() - t0)))
    except KeyboardInterrupt:
        print("\nStopped. Zip the folder", OUT, "and send it.")


if __name__ == "__main__":
    main()
