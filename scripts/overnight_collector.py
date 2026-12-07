#!/usr/bin/env python3
"""Unattended N-link capture orchestrator (research-grade methodology).

One process runs the whole session:
  - auto-detects physical interfaces and maps them to logical links by ROLE:
    carrier (from public-IP org via ipinfo) + kind (mobile vs ftth):
      * USB-tether iface (usb0/enx*/enp*u*)            -> <carrier>-mobile
      * wifi whose SSID is in --hotspot-ssids          -> <carrier>-mobile
      * other wifi / ethernet (router)                 -> <carrier>-ftth
    Multiple ifaces mapping to one role are ONE link with path redundancy
    (USB preferred); every path change is timestamped and logged.
  - per-link latency/loss probes (ping, default 1/s), per-row timestamps
  - periodic byte-capped throughput per link, DOWN and UP (curl, fixed
    endpoints); DNS / TCP-connect / TLS-handshake / TTFB timings from the
    same requests
  - periodic per-link traceroute to the fixed ping target (path changes
    are logged as events)
  - per-capture-iface /proc/net/dev counters (rx/tx/errs/drops) and system
    load, sampled on a fixed cadence
  - links in --light-roles (default airtel-mobile) use small byte caps so
    limited-data SIMs are probed richly but downloaded sparingly
  - isolation guard: /proc/net/dev deltas on non-capture interfaces mark
    the session dirty
  - session metadata (session.json), atomic live.json + web page,
    session_summary.json at stop (mean/median/p95/std/CI95, jitter, loss)
Safety: wall-clock deadline, total byte cap, SIGTERM/SIGINT finalize.
No routing/firewall/system state touched; only this process's sockets bind.
Raw capture.csv is append-only and never rewritten.
"""

import argparse
import csv
import json
import os
import re
import signal
import statistics
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))
PING_RE = re.compile(r"time=(?P<rtt>[\d.]+)\s*ms")
IGNORED_IFACES = {"lo", "tailscale0", "virbr0", "ovs-system", "s1"}
USB_HINTS = ("usb", "enx")           # plus enp*s*f*u* pattern below
USB_RE = re.compile(r"^enp\ds\df*u")  # enp0s20f0u3 style USB net ifaces

PHONE_IFACE = "adb-phone"            # pseudo-iface: phone measured over adb

FIELDS = ["ts_epoch_ms", "ts_ist", "link", "path_iface", "kind", "seq",
          "rtt_ms", "status", "mbps", "bytes", "dns_ms", "conn_ms",
          "tls_ms", "ttfb_ms", "note"]


def now_ist() -> str:
    return datetime.now(IST).isoformat(timespec="seconds")


def run_cmd(cmd, timeout=15):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"


def iface_ipv4(iface: str) -> str:
    rc, out, _ = run_cmd(["ip", "-4", "-o", "addr", "show", iface])
    m = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)", out or "")
    return m.group(1) if m else ""


def iface_ssid(iface: str) -> str:
    rc, out, _ = run_cmd(["iwgetid", "-r", iface], timeout=4)
    return out.strip() if rc == 0 else ""


def iface_kind(iface: str, hotspot_ssids) -> str:
    """mobile vs ftth for this local path."""
    if iface.startswith(USB_HINTS) or USB_RE.match(iface):
        return "mobile"
    ssid = iface_ssid(iface)
    if ssid:
        return "mobile" if ssid in hotspot_ssids else "ftth"
    return "ftth"  # ethernet or unidentified wired path


def is_usb_path(iface: str) -> bool:
    return iface.startswith(USB_HINTS) or bool(USB_RE.match(iface))


def list_ifaces() -> list:
    out = []
    for name in sorted(os.listdir("/sys/class/net")):
        if name in IGNORED_IFACES or name.startswith(("docker", "br-", "veth")):
            continue
        if iface_ipv4(name):
            out.append(name)
    return out


def netdev_counters() -> dict:
    counters = {}
    try:
        with open("/proc/net/dev") as f:
            for line in f.readlines()[2:]:
                name, rest = line.split(":", 1)
                v = rest.split()
                # rx bytes/errs/drops, tx bytes/errs/drops
                counters[name.strip()] = (int(v[0]), int(v[1]), int(v[2]),
                                          int(v[8]), int(v[9]), int(v[10]))
    except Exception:
        pass
    return counters


def load_avg() -> str:
    try:
        with open("/proc/loadavg") as f:
            p = f.read().split()
        return f"load1={p[0]} load5={p[1]} load15={p[2]}"
    except Exception:
        return ""


class Link:
    """A logical link (role like jio-mobile) with redundant local paths."""

    def __init__(self, role: str):
        self.role = role                # "jio-mobile" | "jio-ftth" | ...
        self.carrier = role.split("-")[0]
        self.iface = None               # active bound interface
        self.info = {}                  # iface -> identify dict
        self.path_events = []
        self.rtts = []                  # (monotonic ts, rtt) live window
        self.losses = []                # (monotonic ts, bool)
        self.last_dl_mbps = None
        self.last_ul_mbps = None
        self.last_timings = {}          # dns/conn/tls/ttfb ms from last dl
        self.last_hops = None
        self.total_bytes = 0
        self.probes = 0
        self.lock = threading.Lock()

    def set_iface(self, iface, reason, writer):
        with self.lock:
            if iface == self.iface:
                return
            self.iface = iface
            self.path_events.append({"ts_ist": now_ist(), "iface": iface,
                                     "reason": reason})
        writer.row(self.role, "event", status="path",
                   note=f"iface={iface} reason={reason}", path_iface=iface)

    def tether_mode(self) -> str:
        with self.lock:
            if not self.iface:
                return "down"
            if self.iface == PHONE_IFACE:
                return "phone-adb"
            if is_usb_path(self.iface):
                return "usb"
            ssid = iface_ssid(self.iface)
            return f"wifi:{ssid}" if ssid else "ethernet"


class SessionWriter:
    def __init__(self, path: Path):
        self.lock = threading.Lock()
        self.f = open(path, "a", newline="")
        if path.stat().st_size == 0:
            csv.writer(self.f).writerow(FIELDS)
            self.f.flush()

    def row(self, link, kind, seq="", rtt="", status="ok", mbps="",
            nbytes="", dns="", conn="", tls="", ttfb="", note="",
            path_iface=""):
        with self.lock:
            csv.writer(self.f).writerow(
                [int(time.time() * 1000), now_ist(), link, path_iface, kind,
                 seq, rtt, status, mbps, nbytes, dns, conn, tls, ttfb, note])
            self.f.flush()


class Collector:
    def __init__(self, args):
        self.args = args
        self.stop = threading.Event()
        self.links = {}                 # role -> Link
        self.session_id = datetime.now(IST).strftime("cap-%Y%m%d-%H%M%S")
        self.outdir = Path(args.outdir) / self.session_id
        self.outdir.mkdir(parents=True, exist_ok=True)
        self.writer = SessionWriter(self.outdir / "capture.csv")
        self.dirty_windows = []
        self.events = []
        self.start_monotonic = time.monotonic()
        self.live = {"session_id": self.session_id, "started_ist": now_ist(),
                     "links": {}, "dirty": False, "events": [],
                     "config": vars(args)}
        self.ident_cache = {}           # (iface, ipv4) -> dict
        self.started = False
        self.hotspot_ssids = set(s for s in args.hotspot_ssids.split(",") if s)
        self.light_roles = set(s for s in args.light_roles.split(",") if s)
        self.traceroute_cmd = (["traceroute", "-n", "-I", "-m", "20"]
                               if run_cmd(["which", "traceroute"])[0] == 0
                               else ["tracepath", "-n", "-m", "20"])
        self.zero_full = self._make_zero(args.dl_bytes if args.dl_bytes < args.ul_bytes else args.ul_bytes)
        self.zero_light = self._make_zero(min(args.ul_bytes_light, args.dl_bytes_light))

    def _make_zero(self, n):
        p = Path("/tmp") / f"collector_zero_{n}.bin"
        if not p.exists() or p.stat().st_size != n:
            with open(p, "wb") as f:
                f.truncate(n)
        return str(p)

    # ---- detection ----------------------------------------------------

    def identify_iface(self, iface: str):
        ipv4 = iface_ipv4(iface)
        if not ipv4:
            return None
        key = (iface, ipv4)
        if key in self.ident_cache:
            return self.ident_cache[key]
        rc, out, _ = run_cmd(["curl", "-s4", "--interface", iface, "-m", "10",
                              "ipinfo.io/json"], timeout=12)
        info = {}
        try:
            info = json.loads(out)
        except Exception:
            pass
        org = (info.get("org") or "").lower()
        if "jio" in org or "reliance" in org:
            carrier = "jio"
        elif "airtel" in org or "bharti" in org:
            carrier = "airtel"
        elif "bsnl" in org or "bharat sanchar" in org:
            carrier = "bsnl"
        else:
            carrier = "unknown"
        kind = iface_kind(iface, self.hotspot_ssids)
        result = {"ipv4": ipv4, "carrier": carrier, "kind": kind,
                  "role": f"{carrier}-{kind}",
                  "ssid": iface_ssid(iface),
                  "public_ip": info.get("ip", ""), "org": info.get("org", ""),
                  "city": info.get("city", "")}
        self.ident_cache[key] = result
        return result

    def redetect(self, reason: str):
        """Re-map interfaces to logical links; USB paths win within a role."""
        present = {}
        for iface in list_ifaces():
            info = self.identify_iface(iface)
            if info:
                present[iface] = info
        by_role = {}
        for iface, info in present.items():
            by_role.setdefault(info["role"], []).append(iface)
        for role, ifaces in by_role.items():
            ifaces.sort(key=lambda i: (not is_usb_path(i), i))
            link = self.links.get(role)
            created = link is None
            if created:
                link = Link(role)
                self.links[role] = link
            link.info = present
            link.set_iface(ifaces[0], reason, self.writer)
            if created and self.started:
                threading.Thread(target=self.probe_loop, args=(link,),
                                 daemon=True).start()
                self.log_event(f"new link appeared: {role} on {ifaces[0]}")
        return present

    # ---- probes --------------------------------------------------------

    def probe_loop(self, link: Link):
        seq = 0
        while not self.stop.is_set():
            with link.lock:
                iface = link.iface
            if not iface:
                time.sleep(2)
                continue
            seq += 1
            started = time.monotonic()
            rc, out, _ = run_cmd(["ping", "-c", "1", "-W", "2", "-n", "-I",
                                  iface, self.args.target_ping], timeout=5)
            rtt = None
            m = PING_RE.search(out or "")
            if m:
                rtt = float(m.group("rtt"))
            ok = rc == 0 and rtt is not None
            with link.lock:
                link.probes += 1
                ts = time.monotonic()
                link.rtts.append((ts, rtt)) if ok else None
                link.losses.append((ts, not ok))
                cutoff = ts - 900
                link.rtts = [(t, v) for t, v in link.rtts if t > cutoff]
                link.losses = [(t, v) for t, v in link.losses if t > cutoff]
            self.writer.row(link.role, "ping", seq=seq,
                            rtt=f"{rtt:.2f}" if ok else "",
                            status="ok" if ok else "loss",
                            path_iface=iface or "")
            if not ok and rc != 0:
                if run_cmd(["ip", "-4", "-o", "addr", "show", iface],
                           timeout=3)[1].strip() == "":
                    self.redetect(f"{iface} lost carrier")
            elapsed = time.monotonic() - started
            time.sleep(max(0.05, self.args.ping_interval - elapsed))

    # ---- throughput: down + up with protocol timings -------------------

    def link_caps(self, link: Link):
        if link.role in self.light_roles:
            return self.args.dl_bytes_light, self.args.ul_bytes_light, self.zero_light
        return self.args.dl_bytes, self.args.ul_bytes, self.zero_full

    def transfer_loop(self):
        """Alternating byte-capped downloads and uploads per link."""
        seq = 0
        while not self.stop.is_set():
            for role, link in list(self.links.items()):
                if self.stop.is_set():
                    break
                with link.lock:
                    iface = link.iface
                if not iface or iface == PHONE_IFACE:
                    continue
                dl_b, ul_b, zero = self.link_caps(link)
                if self.bytes_total() + dl_b + ul_b > self.args.max_total_mb * 1e6:
                    self.log_event("byte cap reached; stopping transfers")
                    return
                seq += 1
                self._one_download(link, iface, dl_b, seq)
                if self.stop.is_set():
                    break
                self._one_upload(link, iface, ul_b, zero, seq)
                if self.stop.wait(self.args.dl_interval):
                    return

    CURL_W = ("%{size_download} %{time_total} %{response_code} "
              "%{time_namelookup} %{time_connect} %{time_appconnect} "
              "%{time_starttransfer}")

    def _parse_w(self, out, dur, expect):
        got, code, mbps = 0, "", 0.0
        tim = {}
        parts = (out or "").strip().split()
        if len(parts) >= 7:
            got = int(float(parts[0]))
            code = parts[2]
            mbps = (got * 8 / 1e6) / dur if dur > 0 and got else 0.0
            tim = {"dns": round(float(parts[3]) * 1000, 1),
                   "conn": round(float(parts[4]) * 1000, 1),
                   "tls": round(float(parts[5]) * 1000, 1),
                   "ttfb": round(float(parts[6]) * 1000, 1)}
        status = "ok" if got >= expect else ("partial" if got else "failed")
        return got, code, mbps, tim, status

    def _one_download(self, link, iface, nbytes, seq):
        url = self.args.download_url.format(bytes=nbytes)
        started = time.monotonic()
        rc, out, err = run_cmd(
            ["curl", "-4", "-sS", "--interface", iface,
             "--max-time", str(self.args.dl_timeout),
             "--range", f"0-{nbytes - 1}",
             "--max-filesize", str(nbytes),
             "-o", os.devnull, "-w", self.CURL_W, url],
            timeout=self.args.dl_timeout + 10)
        dur = time.monotonic() - started
        got, code, mbps, tim, status = self._parse_w(out, dur, nbytes)
        with link.lock:
            link.total_bytes += got
            if status == "ok":
                link.last_dl_mbps = round(mbps, 2)
                link.last_timings = tim
        self.writer.row(link.role, "download", seq=seq, status=status,
                        mbps=f"{mbps:.2f}", nbytes=got,
                        dns=tim.get("dns", ""), conn=tim.get("conn", ""),
                        tls=tim.get("tls", ""), ttfb=tim.get("ttfb", ""),
                        note=f"http={code}", path_iface=iface)

    def _one_upload(self, link, iface, nbytes, zero, seq):
        started = time.monotonic()
        rc, out, err = run_cmd(
            ["curl", "-4", "-sS", "--interface", iface,
             "--max-time", str(self.args.dl_timeout),
             "-o", os.devnull, "-w", self.CURL_W,
             "-H", "Content-Type: application/octet-stream",
             "--data-binary", f"@{zero}", self.args.upload_url],
            timeout=self.args.dl_timeout + 10)
        dur = time.monotonic() - started
        parts = (out or "").strip().split()
        # size_download is 0 for POST; derive up volume from request size
        code = parts[2] if len(parts) >= 3 else ""
        ok = rc == 0 and code.startswith("2")
        mbps = (nbytes * 8 / 1e6) / dur if dur > 0 and ok else 0.0
        tim = {}
        if len(parts) >= 7:
            tim = {"dns": round(float(parts[3]) * 1000, 1),
                   "conn": round(float(parts[4]) * 1000, 1),
                   "tls": round(float(parts[5]) * 1000, 1),
                   "ttfb": round(float(parts[6]) * 1000, 1)}
        with link.lock:
            if ok:
                link.total_bytes += nbytes
                link.last_ul_mbps = round(mbps, 2)
        self.writer.row(link.role, "upload", seq=seq,
                        status="ok" if ok else "failed",
                        mbps=f"{mbps:.2f}", nbytes=nbytes if ok else 0,
                        dns=tim.get("dns", ""), conn=tim.get("conn", ""),
                        tls=tim.get("tls", ""), ttfb=tim.get("ttfb", ""),
                        note=f"http={code}", path_iface=iface)

    def bytes_total(self):
        return sum(l.total_bytes for l in self.links.values())

    # ---- phone-as-a-link over adb ---------------------------------------

    def _adb(self, shell_cmd, timeout=15):
        return run_cmd(["adb", "shell", shell_cmd], timeout=timeout)

    def detect_phone(self):
        """Return role for the phone's mobile link if an authorized
        adb device with mobile data is present, else None."""
        if not self.args.phone:
            return None
        rc, out, _ = run_cmd(["adb", "devices"], timeout=8)
        if "\tdevice" not in out:
            return None
        rc, out, _ = self._adb(
            "curl -s -4 -m 8 ipinfo.io/json", timeout=12)
        try:
            info = json.loads(out)
        except Exception:
            return None
        org = (info.get("org") or "").lower()
        carrier = ("jio" if "jio" in org or "reliance" in org else
                   "airtel" if "airtel" in org or "bharti" in org else
                   "unknown")
        self.phone_info = {"public_ip": info.get("ip", ""),
                           "org": info.get("org", ""),
                           "city": info.get("city", ""),
                           "model": self._adb(
                               "getprop ro.product.model", timeout=5)[1].strip(),
                           "rooted": "uid=0" in self._adb("su -c id", timeout=5)[1]}
        return f"{carrier}-mobile"

    def setup_phone(self, role):
        link = self.links.get(role)
        if link is None:
            link = Link(role)
            self.links[role] = link
        link.set_iface(PHONE_IFACE, "phone via adb (USB tether unavailable)",
                       self.writer)
        threading.Thread(target=self.phone_probe_loop, args=(link,),
                         daemon=True).start()
        threading.Thread(target=self.phone_transfer_loop, args=(link,),
                         daemon=True).start()
        threading.Thread(target=self.signal_loop, args=(link,),
                         daemon=True).start()
        self.log_event(f"phone link active: {role} over adb "
                       f"({self.phone_info.get('model')})")

    def phone_probe_loop(self, link: Link):
        seq = 0
        while not self.stop.is_set():
            seq += 1
            started = time.monotonic()
            rc, out, _ = self._adb(
                f"ping -c 1 -W 2 {self.args.target_ping}", timeout=6)
            rtt = None
            m = PING_RE.search(out or "")
            if m:
                rtt = float(m.group("rtt"))
            ok = rc == 0 and rtt is not None
            with link.lock:
                link.probes += 1
                ts = time.monotonic()
                if ok:
                    link.rtts.append((ts, rtt))
                link.losses.append((ts, not ok))
                cutoff = ts - 900
                link.rtts = [(t, v) for t, v in link.rtts if t > cutoff]
                link.losses = [(t, v) for t, v in link.losses if t > cutoff]
            self.writer.row(link.role, "ping", seq=seq,
                            rtt=f"{rtt:.2f}" if ok else "",
                            status="ok" if ok else "loss",
                            path_iface=PHONE_IFACE)
            elapsed = time.monotonic() - started
            time.sleep(max(0.05, self.args.ping_interval - elapsed))

    def phone_transfer_loop(self, link: Link):
        seq = 0
        while not self.stop.is_set():
            dl_b, ul_b, _ = self.link_caps(link)
            if self.bytes_total() + dl_b + ul_b > self.args.max_total_mb * 1e6:
                self.log_event("byte cap reached; stopping phone transfers")
                return
            seq += 1
            w = ("%{size_download} %{time_total} %{response_code} "
                 "%{time_namelookup} %{time_connect} %{time_appconnect} "
                 "%{time_starttransfer}")
            url = self.args.download_url.format(bytes=dl_b)
            started = time.monotonic()
            rc, out, _ = self._adb(
                f"curl -4 -sS -m {self.args.dl_timeout} -o /dev/null "
                f"-w '{w}' '{url}'", timeout=self.args.dl_timeout + 15)
            dur = time.monotonic() - started
            got, code, mbps, tim, status = self._parse_w(out, dur, dl_b)
            with link.lock:
                link.total_bytes += got
                if status == "ok":
                    link.last_dl_mbps = round(mbps, 2)
                    link.last_timings = tim
            self.writer.row(link.role, "download", seq=seq, status=status,
                            mbps=f"{mbps:.2f}", nbytes=got,
                            dns=tim.get("dns", ""), conn=tim.get("conn", ""),
                            tls=tim.get("tls", ""), ttfb=tim.get("ttfb", ""),
                            note=f"http={code}", path_iface=PHONE_IFACE)
            if self.stop.is_set():
                break
            started = time.monotonic()
            rc, out, _ = self._adb(
                f"curl -4 -sS -m {self.args.dl_timeout} -o /dev/null "
                f"-w '{w}' -H 'Content-Type: application/octet-stream' "
                f"--data-binary @/dev/zero "  # android toybox curl: use --data
                f"'{self.args.upload_url}'", timeout=self.args.dl_timeout + 15)
            # toybox curl lacks --data-binary @file for zero bytes streams;
            # fall back to fixed-size zero POST via --data with head -c
            if rc != 0 or "000" in out:
                rc, out, _ = self._adb(
                    f"dd if=/dev/zero bs=1000 count={ul_b // 1000} 2>/dev/null | "
                    f"curl -4 -sS -m {self.args.dl_timeout} -o /dev/null "
                    f"-w '{w}' -H 'Content-Type: application/octet-stream' "
                    f"--data-binary @- '{self.args.upload_url}'",
                    timeout=self.args.dl_timeout + 15)
            dur = time.monotonic() - started
            parts = (out or "").strip().split()
            code = parts[2] if len(parts) >= 3 else ""
            ok = rc == 0 and code.startswith("2")
            mbps = (ul_b * 8 / 1e6) / dur if dur > 0 and ok else 0.0
            tim = {}
            if len(parts) >= 7:
                tim = {"dns": round(float(parts[3]) * 1000, 1),
                       "conn": round(float(parts[4]) * 1000, 1),
                       "tls": round(float(parts[5]) * 1000, 1),
                       "ttfb": round(float(parts[6]) * 1000, 1)}
            with link.lock:
                if ok:
                    link.total_bytes += ul_b
                    link.last_ul_mbps = round(mbps, 2)
            self.writer.row(link.role, "upload", seq=seq,
                            status="ok" if ok else "failed",
                            mbps=f"{mbps:.2f}", nbytes=ul_b if ok else 0,
                            dns=tim.get("dns", ""), conn=tim.get("conn", ""),
                            tls=tim.get("tls", ""), ttfb=tim.get("ttfb", ""),
                            note=f"http={code}", path_iface=PHONE_IFACE)
            if self.stop.wait(self.args.dl_interval):
                return

    NR_RE = re.compile(r"ssRsrp = (-?\d+) ssRsrq = (-?\d+) ssSinr = (-?\d+)")
    LTE_RE = re.compile(r"mLte=CellSignalStrengthLte: rssi=(-?\d+) "
                        r"rsrp=(-?\d+) rsrq=(-?\d+) rssnr=(-?\d+)")
    BAND_RE = re.compile(r"mBands = \[(\d+)\]")
    OP_RE = re.compile(r"mOperatorAlphaLong=([^,]+)")

    def signal_loop(self, link: Link):
        """Per-SIM signal metrics from the phone (60 s cadence)."""
        while not self.stop.is_set():
            rc, out, _ = self._adb("dumpsys telephony.registry", timeout=15)
            if rc == 0 and out:
                # split per mServiceState block: one per SIM
                for block in out.split("mServiceState=")[1:]:
                    ops = self.OP_RE.search(block)
                    op = (ops.group(1).strip().lower() if ops else "")
                    carrier = ("jio" if "jio" in op else
                               "airtel" if "airtel" in op else op or "unknown")
                    nr = self.NR_RE.search(block)
                    lte = self.LTE_RE.search(block)
                    band = self.BAND_RE.search(block)
                    parts = []
                    if nr:
                        parts.append(f"rat=NR ssRsrp={nr.group(1)} "
                                     f"ssRsrq={nr.group(2)} ssSinr={nr.group(3)}")
                    elif lte:
                        parts.append(f"rat=LTE rsrp={lte.group(2)} "
                                     f"rsrq={lte.group(3)} rssnr={lte.group(4)}")
                    if band:
                        parts.append(f"band=n{band.group(1)}")
                    if parts:
                        self.writer.row(f"{carrier}-mobile", "signal",
                                        status="ok", note=" ".join(parts),
                                        path_iface=PHONE_IFACE)
            if self.stop.wait(60):
                return

    # ---- traceroute: path shape per link -------------------------------

    def traceroute_loop(self):
        paths = {}
        while not self.stop.is_set():
            for role, link in list(self.links.items()):
                with link.lock:
                    iface = link.iface
                if not iface:
                    continue
                rc, out, _ = run_cmd(self.traceroute_cmd +
                                     (["-i", iface] if "traceroute" in self.traceroute_cmd[0]
                                      else ["-i", iface]) +
                                     [self.args.target_ping], timeout=60)
                hops = []
                for line in (out or "").splitlines()[1:]:
                    m = re.search(r"(\d+\.\d+\.\d+\.\d+)", line)
                    hops.append(m.group(1) if m else "*")
                sig = ">".join(hops)
                with link.lock:
                    link.last_hops = len(hops)
                changed = paths.get(role) not in (None, sig)
                paths[role] = sig
                self.writer.row(role, "traceroute", status="ok",
                                nbytes=len(hops),
                                note=f"hops={len(hops)} path={sig[:400]}",
                                path_iface=iface)
                if changed:
                    self.log_event(f"path changed on {role}: {sig[:200]}")
            if self.stop.wait(self.args.traceroute_interval_s):
                return

    # ---- isolation guard + netdev + system sampling --------------------

    def guard_loop(self):
        prev = netdev_counters()
        tick = 0
        while not self.stop.wait(10):
            tick += 1
            curr = netdev_counters()
            with_links = {l.iface for l in self.links.values() if l.iface}
            for iface, c in curr.items():
                if iface in IGNORED_IFACES:
                    continue
                p = prev.get(iface, c)
                d_rx, d_tx = c[0] - p[0], c[3] - p[3]
                if iface in with_links:
                    # per-capture-iface counters, every 10 s
                    self.writer.row("", "netdev", status="ok",
                                    nbytes=d_rx + d_tx,
                                    note=(f"iface={iface} rx={c[0]} rx_err={c[1]} "
                                          f"rx_drop={c[2]} tx={c[3]} tx_err={c[4]} "
                                          f"tx_drop={c[5]}"),
                                    path_iface=iface)
                elif (d_rx + d_tx) > self.args.dirty_threshold_bytes:
                    self.mark_dirty(
                        f"background traffic on {iface}: +{d_rx + d_tx} B/10s")
            if tick % 6 == 0:
                self.redetect("periodic rescan")
                la = load_avg()
                if la:
                    self.writer.row("", "system", status="ok", note=la)
            prev = curr
            self.write_live()

    def mark_dirty(self, note: str):
        self.dirty_windows.append({"ts_ist": now_ist(), "note": note})
        self.live["dirty"] = True
        self.log_event("DIRTY: " + note)

    def log_event(self, note: str):
        ev = {"ts_ist": now_ist(), "note": note}
        self.events.append(ev)
        self.live["events"] = (self.live["events"] + [ev])[-50:]
        self.writer.row("", "event", status="info", note=note)

    # ---- live stats + http ----------------------------------------------

    def link_live(self, link: Link):
        with link.lock:
            cur_iface = link.iface
        if not cur_iface:
            mode = "down"
        elif cur_iface == PHONE_IFACE:
            mode = "phone-adb"
        elif is_usb_path(cur_iface):
            mode = "usb"
        else:
            s = iface_ssid(cur_iface)
            mode = f"wifi:{s}" if s else "ethernet"
        with link.lock:
            ts = time.monotonic()
            r1 = [v for t, v in link.rtts if t > ts - 60]
            l1 = [v for t, v in link.losses if t > ts - 60]
            jitter = None
            if len(r1) >= 2:
                d = [abs(b - a) for a, b in zip(r1, r1[1:])]
                jitter = round(statistics.fmean(d), 1)
            return {
                "role": link.role, "carrier": link.carrier,
                "iface": link.iface or "down",
                "tether_mode": mode,
                "light_policy": link.role in self.light_roles,
                "rtt_last": round(link.rtts[-1][1], 1) if link.rtts else None,
                "rtt_avg_1m": round(statistics.fmean(r1), 1) if r1 else None,
                "rtt_p95_1m": round(statistics.quantiles(r1, n=20)[18], 1)
                if len(r1) >= 20 else None,
                "jitter_1m": jitter,
                "loss_1m_pct": round(100 * sum(l1) / len(l1), 1) if l1 else None,
                "probes": link.probes,
                "last_dl_mbps": link.last_dl_mbps,
                "last_ul_mbps": link.last_ul_mbps,
                "timings_ms": link.last_timings,
                "hops": link.last_hops,
                "total_mb": round(link.total_bytes / 1e6, 1),
                "path_events": link.path_events,
            }

    def write_live(self):
        self.live["elapsed_min"] = round(
            (time.monotonic() - self.start_monotonic) / 60, 1)
        self.live["links"] = {r: self.link_live(l) for r, l in self.links.items()}
        tmp = self.outdir / "live.json.tmp"
        tmp.write_text(json.dumps(self.live, indent=1))
        tmp.replace(self.outdir / "live.json")

    def start_http(self):
        live_json = self.outdir / "live.json"

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path.startswith("/live.json"):
                    body = live_json.read_bytes() if live_json.exists() else b"{}"
                    ctype = "application/json"
                else:
                    body = PAGE
                    ctype = "text/html"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = ThreadingHTTPServer(("0.0.0.0", self.args.http_port), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv

    # ---- lifecycle -------------------------------------------------------

    def write_session_meta(self, present):
        meta = {
            "session_id": self.session_id,
            "started_ist": now_ist(),
            "hostname": os.uname().nodename,
            "location_arg": self.args.location,
            "interfaces_seen": present,
            "roles": {r: {"carrier": l.carrier, "iface": l.iface,
                          "light_policy": r in self.light_roles}
                      for r, l in self.links.items()},
            "config": vars(self.args),
            "tools": {
                "ping": run_cmd(["ping", "-V"])[1].strip().splitlines()[0],
                "curl": (run_cmd(["curl", "--version"])[1] or "").splitlines()[0]
                if run_cmd(["curl", "--version"])[1] else "",
                "traceroute": " ".join(self.traceroute_cmd[:1]),
                "python": sys.version.split()[0],
                "collector": Path(__file__).name,
            },
            "notes": self.args.notes,
            "mobility": "stationary",
            "phone": getattr(self, "phone_info", {}),
            "methodology": {
                "isolation": "only capture ifaces carry test traffic; "
                             "/proc/net/dev guard flags background traffic",
                "endpoints": f"ping target {self.args.target_ping}; "
                             f"downloads {self.args.download_url}; "
                             f"uploads {self.args.upload_url}",
                "usb_preferred": True,
                "light_roles": sorted(self.light_roles),
                "stats": "summary with variance and 95% CI written at stop",
            },
        }
        (self.outdir / "session.json").write_text(json.dumps(meta, indent=1))

    def summarize(self):
        import collections
        rtts = collections.defaultdict(list)
        dls = collections.defaultdict(list)
        uls = collections.defaultdict(list)
        loss = collections.defaultdict(lambda: [0, 0])
        with open(self.outdir / "capture.csv") as f:
            for row in csv.DictReader(f):
                if row["kind"] == "ping" and row["link"]:
                    loss[row["link"]][1] += 1
                    if row["status"] == "ok" and row["rtt_ms"]:
                        rtts[row["link"]].append(float(row["rtt_ms"]))
                    else:
                        loss[row["link"]][0] += 1
                elif row["kind"] == "download" and row["status"] == "ok" and row["mbps"]:
                    dls[row["link"]].append(float(row["mbps"]))
                elif row["kind"] == "upload" and row["status"] == "ok" and row["mbps"]:
                    uls[row["link"]].append(float(row["mbps"]))

        def stats(v):
            n = len(v)
            if not n:
                return None
            mean = statistics.fmean(v)
            std = statistics.stdev(v) if n > 1 else 0.0
            return {"n": n, "mean": round(mean, 2),
                    "median": round(statistics.median(v), 2),
                    "p95": round(statistics.quantiles(v, n=20)[18], 2) if n >= 20 else None,
                    "std": round(std, 2),
                    "ci95": round(1.96 * std / (n ** 0.5), 2) if n > 1 else None}

        summary = {"session_id": self.session_id, "ended_ist": now_ist(),
                   "dirty_windows": self.dirty_windows, "links": {}}
        for role in set(list(rtts) + list(dls) + list(uls) + list(loss)):
            entry = {}
            v = rtts.get(role, [])
            if v:
                entry["rtt"] = stats(v)
                d = [abs(b - a) for a, b in zip(v, v[1:])]
                if d:
                    entry["jitter_mean"] = round(statistics.fmean(d), 2)
            lo, tot = loss.get(role, [0, 0])
            entry["loss_pct"] = round(100 * lo / tot, 3) if tot else None
            if dls.get(role):
                entry["download_mbps"] = stats(dls[role])
            if uls.get(role):
                entry["upload_mbps"] = stats(uls[role])
            link = self.links.get(role)
            if link:
                entry["total_mb"] = round(link.total_bytes / 1e6, 1)
                entry["path_events"] = link.path_events
            summary["links"][role] = entry
        (self.outdir / "session_summary.json").write_text(
            json.dumps(summary, indent=1))
        return summary

    def run(self):
        present = self.redetect("session start")
        if not self.links:
            print("FATAL: no usable interfaces found", file=sys.stderr)
            return 2
        self.write_session_meta(present)
        self.log_event("session start; links: " + ", ".join(
            f"{r} on {l.iface}" for r, l in self.links.items()))
        srv = self.start_http()
        self.log_event(f"live stats on http://0.0.0.0:{self.args.http_port}")
        for link in self.links.values():
            threading.Thread(target=self.probe_loop, args=(link,),
                             daemon=True).start()
        threading.Thread(target=self.transfer_loop, daemon=True).start()
        threading.Thread(target=self.guard_loop, daemon=True).start()
        threading.Thread(target=self.traceroute_loop, daemon=True).start()
        self.started = True
        self.phone_info = {}
        prole = self.detect_phone()
        if prole:
            self.setup_phone(prole)

        def stop_handler(*_):
            self.stop.set()
        signal.signal(signal.SIGTERM, stop_handler)
        signal.signal(signal.SIGINT, stop_handler)

        deadline = self.start_monotonic + self.args.max_runtime_s
        while not self.stop.is_set():
            if time.monotonic() > deadline:
                self.log_event("wall-clock deadline reached")
                break
            time.sleep(1)
        time.sleep(2)  # let in-flight curls finish writing rows
        summary = self.summarize()
        self.write_live()
        srv.shutdown()
        self.log_event("session end")
        print(json.dumps({"session_id": self.session_id,
                          "outdir": str(self.outdir),
                          "links": list(summary["links"])}, indent=1))
        return 0


PAGE = """<!doctype html><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>SD-WAN capture - live</title>
<style>
body{font-family:system-ui,monospace;background:#0b0f14;color:#d7e0ea;margin:0;padding:14px}
h1{font-size:16px;margin:0 0 10px}
.card{background:#131a22;border:1px solid #26313d;border-radius:8px;padding:10px 12px;margin:8px 0}
.card h2{font-size:14px;margin:0 0 6px;color:#7fd4ff}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:4px 14px;font-size:13px}
.k{color:#8aa0b4}.v{text-align:right}
.bad{color:#ff8484}.ok{color:#8be28b}
#ev{font-size:11px;color:#8aa0b4;margin-top:10px;white-space:pre-wrap}
</style>
<h1>SD-WAN capture <span id=meta></span></h1>
<div id=app>loading...</div>
<div id=ev></div>
<script>
async function go(){
try{
 const d = await (await fetch('live.json?'+Date.now())).json();
 document.getElementById('meta').textContent =
   ' | ' + d.session_id + ' | ' + (d.elapsed_min||0) + ' min' +
   (d.dirty ? ' | DIRTY (background traffic!)' : '');
 let h = '';
 for (const [role,l] of Object.entries(d.links||{})){
   const t = l.timings_ms||{};
   h += '<div class=card><h2>'+role+(l.light_policy?' (light)':'')+'</h2><div class=grid>'
     +'<span class=k>iface</span><span class=v>'+l.iface+' ('+l.tether_mode+')</span>'
     +'<span class=k>RTT last/avg/p95</span><span class=v>'+(l.rtt_last??'-')+' / '+(l.rtt_avg_1m??'-')+' / '+(l.rtt_p95_1m??'-')+' ms</span>'
     +'<span class=k>jitter / loss 1m</span><span class=v>'+(l.jitter_1m??'-')+' ms / '+(l.loss_1m_pct??'-')+'%</span>'
     +'<span class=k>down / up</span><span class=v>'+(l.last_dl_mbps??'-')+' / '+(l.last_ul_mbps??'-')+' Mbps</span>'
     +'<span class=k>dns/conn/tls/ttfb</span><span class=v>'+(t.dns??'-')+'/'+(t.conn??'-')+'/'+(t.tls??'-')+'/'+(t.ttfb??'-')+' ms</span>'
     +'<span class=k>hops</span><span class=v>'+(l.hops??'-')+'</span>'
     +'<span class=k>probes</span><span class=v>'+l.probes+'</span>'
     +'<span class=k>collected</span><span class=v>'+l.total_mb+' MB</span>'
     +'</div></div>';
 }
 document.getElementById('app').innerHTML = h || 'no links yet';
 document.getElementById('ev').textContent =
   (d.events||[]).slice(-8).map(e=>e.ts_ist+'  '+e.note).join('\\n');
}catch(e){document.getElementById('app').textContent='collector starting...';}
}
go(); setInterval(go, 3000);
</script>""".encode()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--target-ping", default="1.1.1.1")
    ap.add_argument("--download-url",
                    default="https://speed.cloudflare.com/__down?bytes={bytes}")
    ap.add_argument("--upload-url", default="https://speed.cloudflare.com/__up")
    ap.add_argument("--ping-interval", type=float, default=1.0)
    ap.add_argument("--dl-interval", type=int, default=300,
                    help="seconds between per-link down+up samples")
    ap.add_argument("--dl-bytes", type=int, default=25_000_000)
    ap.add_argument("--ul-bytes", type=int, default=5_000_000)
    ap.add_argument("--dl-bytes-light", type=int, default=500_000,
                    help="download cap for light roles (limited-data links)")
    ap.add_argument("--ul-bytes-light", type=int, default=200_000)
    ap.add_argument("--light-roles", default="airtel-mobile",
                    help="comma-separated roles on the sparing policy")
    ap.add_argument("--hotspot-ssids", default="not iPhone",
                    help="comma-separated phone hotspot SSIDs (-> -mobile)")
    ap.add_argument("--traceroute-interval-s", type=int, default=900)
    ap.add_argument("--dl-timeout", type=int, default=120)
    ap.add_argument("--max-runtime-s", type=int, default=12 * 3600)
    ap.add_argument("--max-total-mb", type=float, default=120_000,
                    help="structural safety cap (default 120 GB)")
    ap.add_argument("--dirty-threshold-bytes", type=int, default=1_000_000)
    ap.add_argument("--http-port", type=int, default=8789)
    ap.add_argument("--outdir", default=str(Path.home() / "Projects" /
                    "Major Project" / "data" / "captures"))
    ap.add_argument("--phone", action="store_true", default=False,
                    help="enable adb phone link (DISABLED by default: 1/s adb "
                         "shell churn suspected in phone soft-reboots 2026-12-07; "
                         "prefer the on-phone Termux collector instead)")
    ap.add_argument("--location", default="")
    ap.add_argument("--notes", default="")
    args = ap.parse_args()
    sys.exit(Collector(args).run())


if __name__ == "__main__":
    main()
