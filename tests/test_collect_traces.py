"""Offline tests for scripts/collect_traces.py. No network, no subprocess to real tools."""
import csv
import importlib.util
import json
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

SPEC = importlib.util.spec_from_file_location(
    "collect_traces", Path(__file__).resolve().parents[1] / "scripts" / "collect_traces.py"
)
ct = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ct)


def _args(tmp_path, *extra):
    return ct.build_parser().parse_args(
        ["--target", "t.example", "--label", "L", "--out", str(tmp_path / "o.csv"), *extra]
    )


def _rows(path):
    return list(csv.DictReader(open(path)))


def _fake_run(returncode=0, mbps=100.0, nbytes=1_000_000, calls=None):
    def run(cmd, **kw):
        if calls is not None:
            calls.append((cmd, kw))
        out = json.dumps({"end": {"sum_received": {"bits_per_second": mbps * 1e6, "bytes": nbytes}}})
        return subprocess.CompletedProcess(cmd, returncode, stdout=out, stderr="")
    return run


def test_legacy_defaults_unchanged(tmp_path):
    a = _args(tmp_path)
    assert a.ping_interval == 0.2 and a.iperf_interval == 600 and a.iperf_duration == 10
    assert a.iperf_reverse is False and a.iperf_bytes is None
    assert a.max_runtime_s is None and a.max_iperf_runs is None
    assert a.max_total_iperf_mb is None and a.max_iperf_failures is None
    assert ct.build_iperf_cmd("iperf3", a) == ["iperf3", "-c", "t.example", "-t", "10", "-J"]
    assert ct.build_ping_cmd("ping", a) == ["ping", "-n", "-i", "0.2", "t.example"]


def test_header_unchanged(tmp_path):
    ct.Writer(str(tmp_path / "h.csv"))
    assert open(tmp_path / "h.csv").readline().strip() == "ts_epoch_ms,label,kind,seq,rtt_ms,bps"


def test_reverse_flag_is_download_and_bind_and_bytes(tmp_path):
    a = _args(tmp_path, "--iperf-reverse", "--interface", "wlan0")
    cmd = ct.build_iperf_cmd("iperf3", a)
    assert "-R" in cmd and cmd[cmd.index("--bind-dev") + 1] == "wlan0" and "-t" in cmd
    b = _args(tmp_path, "--iperf-bytes", "50000000", "--iperf-reverse")
    cmd = ct.build_iperf_cmd("iperf3", b)
    assert cmd[cmd.index("-n") + 1] == "50000000" and "-t" not in cmd


def test_iperf_target_overrides(tmp_path):
    a = _args(tmp_path, "--iperf-target", "s.example")
    assert ct.build_iperf_cmd("iperf3", a)[2] == "s.example"


def test_run_once_success_writes_mbps(tmp_path, monkeypatch):
    monkeypatch.setattr(ct, "_run_child", _fake_run(mbps=123.4567, nbytes=777))
    a = _args(tmp_path)
    w = ct.Writer(a.out)
    ok, n = ct.run_iperf_once(w, a, "iperf3")
    assert ok and n == 777
    last = _rows(a.out)[-1]
    assert last["kind"] == "iperf" and last["bps"] == "123.457" and last["rtt_ms"] == ""


def test_run_once_failure_and_exception_write_empty_row(tmp_path, monkeypatch):
    a = _args(tmp_path)
    w = ct.Writer(a.out)
    monkeypatch.setattr(ct, "_run_child", _fake_run(returncode=1))
    assert ct.run_iperf_once(w, a, "iperf3") == (False, 0)

    def boom(*x, **k):
        raise subprocess.TimeoutExpired("x", 1)
    monkeypatch.setattr(ct, "_run_child", boom)
    assert ct.run_iperf_once(w, a, "iperf3") == (False, 0)
    rows = [r for r in _rows(a.out) if r["kind"] == "iperf"]
    assert [r["bps"] for r in rows] == ["", ""]


def test_hard_timeout_passed_to_subprocess(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(ct, "_run_child", _fake_run(calls=calls))
    a = _args(tmp_path, "--iperf-bytes", "1000", "--iperf-duration", "20")
    ct.run_iperf_once(ct.Writer(a.out), a, "iperf3")
    assert calls[0][1]["timeout"] == 50


def _loop(tmp_path, monkeypatch, *extra, **run_kw):
    sleeps = []
    monkeypatch.setattr(ct, "_run_child", _fake_run(**run_kw))
    a = _args(tmp_path, *extra)
    w = ct.Writer(a.out)
    stop = threading.Event()
    ct.iperf_loop(w, a, "iperf3", stop, sleep=lambda s: sleeps.append(s))
    return a, sleeps, stop


def test_max_runs_stops_and_logs(tmp_path, monkeypatch):
    a, sleeps, stop = _loop(tmp_path, monkeypatch, "--max-iperf-runs", "3")
    rows = _rows(a.out)
    assert sum(r["kind"] == "iperf" for r in rows) == 3
    assert "max_iperf_runs=3" in rows[-1]["bps"] and stop.is_set()


def test_total_mb_budget_stops_after_exceeding(tmp_path, monkeypatch):
    a, _, _ = _loop(tmp_path, monkeypatch, "--max-total-iperf-mb", "2.5", nbytes=1_000_000)
    rows = _rows(a.out)
    assert sum(r["kind"] == "iperf" for r in rows) == 3  # 1+1+1 MB crosses 2.5
    assert "bytes_moved=3000000" in rows[-1]["bps"]


def test_consecutive_failures_stop_and_never_retry_immediately(tmp_path, monkeypatch):
    a, sleeps, _ = _loop(tmp_path, monkeypatch, "--max-iperf-failures", "3", "--iperf-interval", "5", returncode=1)
    rows = _rows(a.out)
    assert sum(r["kind"] == "iperf" for r in rows) == 3
    assert "max_iperf_failures=3" in rows[-1]["bps"]
    # first sleep is the initial offset; every later wait is at least the backoff
    assert all(s >= ct.FAILURE_BACKOFF_S for s in sleeps[1:]) and len(sleeps) == 3


def test_success_resets_failure_count(tmp_path, monkeypatch):
    seq = iter([1, 0, 1, 0, 1, 0])

    def run(cmd, **kw):
        rc = next(seq)
        out = json.dumps({"end": {"sum_received": {"bits_per_second": 1e6, "bytes": 1}}})
        return subprocess.CompletedProcess(cmd, rc, stdout=out, stderr="")
    monkeypatch.setattr(ct, "_run_child", run)
    a = _args(tmp_path, "--max-iperf-failures", "2", "--max-iperf-runs", "6")
    ct.iperf_loop(ct.Writer(a.out), a, "iperf3", threading.Event(), sleep=lambda s: None)
    assert "max_iperf_runs=6" in _rows(a.out)[-1]["bps"]


def test_preset_stop_event_runs_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(ct, "_run_child", lambda *a, **k: pytest.fail("must not run"))
    a = _args(tmp_path)
    stop = threading.Event()
    stop.set()
    ct.iperf_loop(ct.Writer(a.out), a, "iperf3", stop)


def test_max_runtime_passes_ping_deadline(tmp_path):
    a = _args(tmp_path, "--max-runtime-s", "900", "--interface", "wlan0")
    cmd = ct.build_ping_cmd("ping", a)
    assert cmd[cmd.index("-w") + 1] == "900" and cmd[cmd.index("-I") + 1] == "wlan0"


def test_run_records_direction_and_limits_and_parses_ping(tmp_path, monkeypatch):
    class P:
        pid = 2**22 + 12345
        def poll(self): return 0
        def wait(self, timeout=None): return 0
        stdout = iter([
            "64 bytes from x: icmp_seq=1 ttl=50 time=41.2 ms\n",
            "garbage\n",
            "64 bytes from x: icmp_seq=3 ttl=50 time=39.9 ms\n",
        ])
    monkeypatch.setattr(ct.shutil, "which", lambda n: "/usr/bin/" + n)
    monkeypatch.setattr(ct.subprocess, "Popen", lambda *a, **k: P())
    started = []
    monkeypatch.setattr(ct.threading.Thread, "start", lambda self: started.append(self))
    a = _args(tmp_path, "--iperf-reverse", "--max-runtime-s", "60", "--max-iperf-runs", "2")
    ct.run(a)
    rows = _rows(a.out)
    meta = " ".join(r["bps"] for r in rows if r["kind"] == "meta")
    assert "direction=download(-R)" in meta and "unit_in_bps_column=Mbps" in meta
    assert "max_runtime_s=60" in meta and "max_iperf_runs=2" in meta
    pings = [r for r in rows if r["kind"] == "ping"]
    assert [(p["seq"], p["rtt_ms"]) for p in pings] == [("1", "41.2"), ("3", "39.9")]
    assert len(started) >= 1 and rows[-1]["bps"] == "collector end"


def test_run_default_direction_is_labelled_upload(tmp_path, monkeypatch):
    class P:
        pid = 2**22 + 12345
        def poll(self): return 0
        def wait(self, timeout=None): return 0
        stdout = iter([])
    monkeypatch.setattr(ct.shutil, "which", lambda n: "/usr/bin/" + n)
    monkeypatch.setattr(ct.subprocess, "Popen", lambda *a, **k: P())
    monkeypatch.setattr(ct.threading.Thread, "start", lambda self: None)
    a = _args(tmp_path)
    ct.run(a)
    assert "direction=upload(legacy)" in " ".join(r["bps"] for r in _rows(a.out) if r["kind"] == "meta")


def _fake_run_intervals():
    ivs = [{"sum": {"end": float(i + 1), "bits_per_second": (50 + i) * 1e6}} for i in range(3)]

    def run(cmd, **kw):
        out = json.dumps({"intervals": ivs, "end": {"sum_received": {"bits_per_second": 51e6, "bytes": 99}}})
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
    return run


def test_intervals_off_by_default_no_extra_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(ct, "_run_child", _fake_run_intervals())
    a = _args(tmp_path)
    assert "-i" not in ct.build_iperf_cmd("iperf3", a)
    ct.run_iperf_once(ct.Writer(a.out), a, "iperf3")
    assert {r["kind"] for r in _rows(a.out)} == {"iperf"}


def test_intervals_rows_timestamped_and_ordered(tmp_path, monkeypatch):
    monkeypatch.setattr(ct, "_run_child", _fake_run_intervals())
    monkeypatch.setattr(ct.time, "time", lambda: 1000.0)
    a = _args(tmp_path, "--iperf-intervals", "--iperf-reverse")
    cmd = ct.build_iperf_cmd("iperf3", a)
    assert cmd[cmd.index("-i") + 1] == "1"
    ct.run_iperf_once(ct.Writer(a.out), a, "iperf3")
    rows = [r for r in _rows(a.out) if r["kind"] == "iperf_int"]
    assert [(r["seq"], r["bps"], r["ts_epoch_ms"]) for r in rows] == [
        ("0", "50.000", "1001000"), ("1", "51.000", "1002000"), ("2", "52.000", "1003000")]
    assert _rows(a.out)[-1]["kind"] == "iperf"


# ---- shutdown, wall-clock deadline, process groups -------------------------------------

def _clock_loop(tmp_path, monkeypatch, run_s, *extra):
    """Run iperf_loop on a fake clock. Returns (rows, run_start_times_s, final_clock_s)."""
    t = [0.0]
    starts = []

    def fake_child(cmd, **kw):
        starts.append(t[0])
        t[0] += run_s
        out = json.dumps({"end": {"sum_received": {"bits_per_second": 1e8, "bytes": 1}}})
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
    monkeypatch.setattr(ct, "_run_child", fake_child)
    a = _args(tmp_path, "--iperf-duration", "60", "--iperf-interval", "300", *extra)
    ct.iperf_loop(ct.Writer(a.out), a, "iperf3", threading.Event(),
                  deadline=7860.0, sleep=lambda s: t.__setitem__(0, t[0] + s), now=lambda: t[0])
    return _rows(a.out), starts, t[0]


def test_pilot_timeline_24_runs_fit_in_7860s(tmp_path, monkeypatch):
    rows, starts, end = _clock_loop(tmp_path, monkeypatch, 61.0, "--max-iperf-runs", "24")
    assert len(starts) == 24 and starts[0] == 300.0 and starts[1] - starts[0] == 301.0
    assert starts[-1] == 300 + 23 * 301  # 7223 s; last test ends at 7284 s, before 7860 s
    assert "max_iperf_runs=24" in rows[-1]["bps"]


def test_pilot_timeline_slow_tests_stop_at_deadline_not_mid_test(tmp_path, monkeypatch):
    rows, starts, _ = _clock_loop(tmp_path, monkeypatch, 90.0, "--max-iperf-runs", "24")
    assert len(starts) < 24 and starts[-1] + 60 + 1 <= 7860.0 + 90  # last start had >= 61 s left
    assert "iperf stop: deadline" in rows[-1]["bps"]


def test_run_child_timeout_kills_process_group():
    import os, time as _t
    with pytest.raises(subprocess.TimeoutExpired):
        ct._run_child(["sh", "-c", "sleep 30 & sleep 30"], timeout=1)
    _t.sleep(0.3)
    out = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True).stdout
    assert "sleep 30" not in out.replace("sh -c sleep 30 & sleep 30", "")


def _stub_env(tmp_path):
    bindir = tmp_path / "stubbin_unique"
    bindir.mkdir()
    (bindir / "ping").write_text("#!/usr/bin/env python3\nimport time\nn=0\nwhile True:\n    n+=1\n    print(f'64 bytes from x: icmp_seq={n} ttl=1 time=1.0 ms', flush=True)\n    time.sleep(0.2)\n")
    (bindir / "iperf3").write_text("#!/usr/bin/env python3\nimport time\ntime.sleep(60)\n")
    for f in bindir.iterdir():
        f.chmod(0o755)
    import os
    return dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}"), str(bindir)


def _stubs_left(bindir):
    out = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True).stdout
    return [l for l in out.splitlines() if bindir in l]


def _collector(tmp_path, env, *extra):
    script = Path(__file__).resolve().parents[1] / "scripts" / "collect_traces.py"
    return subprocess.Popen(
        ["python3", str(script), "--target", "192.0.2.1", "--label", "L",
         "--out", str(tmp_path / "x.csv"), "--iperf-interval", "1", "--iperf-duration", "60", *extra],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def test_sigterm_mid_iperf_leaves_no_children(tmp_path):
    import signal as sg, time as _t
    env, bindir = _stub_env(tmp_path)
    p = _collector(tmp_path, env)
    _t.sleep(3)  # ping stub and a running iperf stub exist now
    assert len(_stubs_left(bindir)) >= 2
    p.send_signal(sg.SIGTERM)
    assert p.wait(timeout=15) is not None
    _t.sleep(0.5)
    assert _stubs_left(bindir) == []
    meta = " ".join(r["bps"] for r in _rows(tmp_path / "x.csv") if r["kind"] == "meta")
    assert "collector stop: signal SIGTERM" in meta and "collector end" in meta


def test_wall_clock_deadline_kills_everything_even_mid_iperf(tmp_path):
    import time as _t
    env, bindir = _stub_env(tmp_path)
    t0 = _t.time()
    p = _collector(tmp_path, env, "--max-runtime-s", "5")
    p.wait(timeout=20)
    assert _t.time() - t0 < 12
    _t.sleep(0.5)
    assert _stubs_left(bindir) == []
    meta = " ".join(r["bps"] for r in _rows(tmp_path / "x.csv") if r["kind"] == "meta")
    assert "wall-clock deadline max_runtime_s=5" in meta
