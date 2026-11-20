"""Tests for the live dual-link session runner (fake transport, no traffic).

The runner is exercised through its transport/clock/preflight seams so no
real network traffic occurs. Failures must be preserved explicitly, the
byte ledger counts actual received bytes, and exit paths always write the
session metadata.
"""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location(
        "live_session", REPO_ROOT / "scripts" / "live_session.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ls = _load()


class FakeTransport:
    """Scripted transport: results queued in order."""

    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def run(self, dev, nbytes):
        self.calls.append((dev, nbytes))
        if not self.results:
            return ls.FlowResult("failed", 0, 1.0, error="script_exhausted")
        item = self.results.pop(0)
        if callable(item):
            return item(dev, nbytes)
        return item


def ok(nbytes=1000):
    return ls.FlowResult("ok", nbytes, 1.0, http_code="200")


def make_args(tmp_path, **over):
    base = dict(
        out=str(tmp_path / "sess"),
        links="bb=fake0,five_g=fake1",
        strategies=["fixed:bb", "fixed:five_g"],
        flows_per_strategy=2,
        bytes_per_flow=1000,
        telemetry_csv=None,
        telemetry_window_s=30.0,
        seed=0,
        inter_flow_gap_s=0.0,
        max_runtime_s=3600,
        max_total_mb=None,
        max_flow_failures=3,
        dry_run=False,
        assignment="interleaved",
    )
    base.update(over)
    return SimpleNamespace(**base)


def run(args, transport, **kw):
    kw.setdefault("preflight", lambda dev: True)
    kw.setdefault("sleep", lambda s: None)
    return ls.run_session(args, transport, **kw)


def read_flows(path):
    import csv

    with open(path + ".flows.csv", newline="") as f:
        return list(csv.DictReader(f))


def test_schedule_is_deterministic_and_balanced():
    a = ls.build_schedule(["x", "y", "z"], 4, seed=7)
    b = ls.build_schedule(["x", "y", "z"], 4, seed=7)
    assert a == b
    assert len(a) == 12
    for s in ("x", "y", "z"):
        assert a.count(s) == 4
    # interleaved, not blocked
    assert a[:3] != ["x", "x", "x"]


def test_ok_flows_recorded_with_actual_sizes(tmp_path):
    args = make_args(tmp_path)
    t = FakeTransport([ok(), ok(), ok(), ok()])
    sess = run(args, t)
    rows = read_flows(args.out)
    assert len(rows) == 4
    assert all(r["status"] == "ok" for r in rows)
    assert all(r["bytes_received"] == "1000" for r in rows)
    assert t.calls[0][0] == "fake0" and t.calls[1][0] == "fake1"
    assert sess["stop_reason"] == "completed"
    assert sess["ledger_bytes"] == 4000
    assert json.loads(open(args.out + ".session.json").read())["schedule"]


def test_partial_and_failed_flows_preserved(tmp_path):
    args = make_args(tmp_path)
    results = [
        ls.FlowResult("partial", 400, 1.0, http_code="200",
                      error="size_mismatch:400!=1000"),
        ls.FlowResult("failed", 0, 1.0, error="curl_rc_7"),
        ok(),
        ok(),
    ]
    t = FakeTransport(results)
    sess = run(args, t)
    rows = read_flows(args.out)
    assert [r["status"] for r in rows] == ["partial", "failed", "ok", "ok"]
    assert rows[0]["error"].startswith("size_mismatch")
    assert rows[1]["error"] == "curl_rc_7"
    assert sess["ledger_bytes"] == 2400  # actual bytes only


def test_consecutive_failure_stop(tmp_path):
    args = make_args(tmp_path, flows_per_strategy=4, max_flow_failures=2)
    fail = ls.FlowResult("failed", 0, 1.0, error="curl_rc_7")
    t = FakeTransport([fail, fail, ok(), ok()])
    sess = run(args, t)
    rows = read_flows(args.out)
    assert len(rows) == 2
    assert sess["stop_reason"] == "consecutive_flow_failures"


def test_deadline_stops_before_next_flow(tmp_path):
    args = make_args(tmp_path, flows_per_strategy=4)
    ticks = iter([0.0, 5.0, 5000.0])  # third check exceeds deadline
    t = FakeTransport([ok()] * 8)
    sess = run(args, t, clock=lambda: next(ticks, 99999.0))
    assert sess["stop_reason"] == "deadline"
    assert sess["flows_attempted"] == 1


def test_byte_cap_blocks_next_flow(tmp_path):
    args = make_args(tmp_path, flows_per_strategy=4, max_total_mb=0.0025)
    big = ls.FlowResult("ok", 1000, 1.0, http_code="200")
    t = FakeTransport([big] * 8)
    sess = run(args, t)
    assert sess["stop_reason"] == "byte_cap"
    assert sess["ledger_bytes"] == 2000  # 2 x 1000 fits; third would exceed
    assert len(read_flows(args.out)) == 2


def test_preflight_failure_records_and_exits(tmp_path):
    args = make_args(tmp_path)
    t = FakeTransport([ok()])
    sess = run(args, t, preflight=lambda dev: False)
    assert sess["stop_reason"].startswith("preflight_failed")
    assert t.calls == []
    assert Path(args.out + ".session.json").exists()


def test_lowest_rtt_strategy_uses_telemetry(tmp_path):
    tele = tmp_path / "tele.csv"
    tele.write_text(
        "ts_epoch_ms,label,kind,seq,rtt_ms,bps\n"
        "1000,bb,ping,1,50.0,\n"
        "2000,bb,ping,2,60.0,\n"
        "1000,five_g,ping,1,20.0,\n"
        "2000,five_g,ping,2,30.0,\n"
    )
    assert ls.lowest_rtt_label(str(tele), ["bb", "five_g"], 60.0, 3000) == "five_g"
    # outside the window -> no samples -> None (explicit unavailability)
    assert ls.lowest_rtt_label(str(tele), ["bb", "five_g"], 1.0, 999000) is None


def test_lowest_rtt_without_telemetry_records_explicit_failure(tmp_path):
    args = make_args(tmp_path, strategies=["lowest-rtt"], flows_per_strategy=2)
    sess = run(args, FakeTransport([]))
    rows = read_flows(args.out)
    assert all(r["error"] == "strategy_unavailable" for r in rows)
    assert all(r["status"] == "failed" for r in rows)
    assert sess["ledger_bytes"] == 0


def test_alternate_strategy_cycles_links(tmp_path):
    args = make_args(tmp_path, strategies=["alternate"], flows_per_strategy=4)
    t = FakeTransport([ok()] * 4)
    run(args, t)
    devs = [c[0] for c in t.calls]
    assert devs == ["fake0", "fake1", "fake0", "fake1"]


def test_unknown_strategy_fails_closed(tmp_path):
    args = make_args(tmp_path, strategies=["bogus"], flows_per_strategy=1)
    sess = run(args, FakeTransport([ok()]))
    rows = read_flows(args.out)
    assert rows[0]["error"] == "strategy_unavailable"
    assert sess["ledger_bytes"] == 0


def test_dry_run_writes_plan_without_traffic(tmp_path):
    args = make_args(tmp_path, dry_run=True)
    t = FakeTransport([ok()])
    sess = run(args, t)
    assert sess["stop_reason"] == "dry_run"
    assert t.calls == []
    plan = json.loads(open(args.out + ".session.json").read())
    assert len(plan["schedule"]) == 4
    assert plan["structural_bytes"] == 4000


def test_curl_cmd_enforces_receive_bounds():
    cmd = ls.build_curl_cmd("http://x/?bytes=1000", "fake0", 1000, 60)
    assert "--range" in cmd and "0-999" in cmd
    assert "--max-filesize" in cmd and "1000" in cmd
    assert "--interface" in cmd and "fake0" in cmd


class _FakeProc:
    def __init__(self, out, err="", rc=0):
        self._out, self._err, self.returncode, self.pid = out, err, rc, 1

    def communicate(self, timeout=None):
        return self._out, self._err

    def wait(self):
        return self.returncode


def test_curl_transport_accepts_206_partial_content():
    def popen(cmd, **kw):
        return _FakeProc("1000 0.5 206")
    t = ls.CurlTransport("http://x/?bytes={bytes}", 60, popen=popen)
    res = t.run("fake0", 1000)
    assert res.status == "ok" and res.bytes_received == 1000


def test_curl_transport_flags_size_mismatch():
    def popen(cmd, **kw):
        return _FakeProc("400 0.5 206")
    t = ls.CurlTransport("http://x/?bytes={bytes}", 60, popen=popen)
    res = t.run("fake0", 1000)
    assert res.status == "partial" and res.bytes_received == 400


def test_random_assignment_logs_propensity(tmp_path):
    args = make_args(tmp_path, assignment="random", seed=42)
    args2 = make_args(tmp_path / "b", assignment="random", seed=42)
    t = FakeTransport([ok()] * 4)
    sess = run(args, t)
    rows = read_flows(args.out)
    assert sess["assignment"]["mode"] == "random"
    assert sess["assignment"]["propensity_per_flow"] == 0.5
    assert all(r["propensity"] == "0.5" for r in rows)
    assert sess["schedule"] == ls.build_schedule(
        args2.strategies, args2.flows_per_strategy, 42, mode="random")


def test_interleaved_assignment_marks_support_not_established(tmp_path):
    args = make_args(tmp_path)
    sess = run(args, FakeTransport([ok()] * 4))
    assert sess["assignment"]["mode"] == "interleaved"
    assert sess["assignment"]["propensity_per_flow"] is None
    assert "not established" in sess["assignment"]["note"]
    rows = read_flows(args.out)
    assert all(r["propensity"] == "" for r in rows)


def test_lowest_rtt_reads_multiple_telemetry_files(tmp_path):
    t1 = tmp_path / "a.csv"
    t2 = tmp_path / "b.csv"
    t1.write_text(
        "ts_epoch_ms,label,kind,seq,rtt_ms,bps\n"
        "1000,bb,ping,1,50.0,\n"
    )
    t2.write_text(
        "ts_epoch_ms,label,kind,seq,rtt_ms,bps\n"
        "1000,five_g,ping,1,20.0,\n"
    )
    got = ls.lowest_rtt_label(f"{t1},{t2}", ["bb", "five_g"], 60.0, 3000)
    assert got == "five_g"


def test_wire_counters_recorded_with_interface_semantics(tmp_path):
    args = make_args(tmp_path)
    t = FakeTransport([ok()] * 4)
    sess = run(args, t, counter_reader=lambda links: {
        label: {"rx_bytes": 1000, "tx_bytes": 500} for label in links})
    wire = sess["wire_bytes"]
    assert wire["bb"]["rx_bytes"] == 0 and wire["bb"]["tx_bytes"] == 0
    assert "not isolated" in wire["bb"]["note"]
    assert "not a literal total wire bound" in sess["ledger_note"]
    assert "may miss lower-layer overhead" in wire["bb"]["note"]


def test_wire_counters_none_when_unreadable(tmp_path):
    args = make_args(tmp_path)
    t = FakeTransport([ok()] * 4)
    sess = run(args, t, counter_reader=lambda links: {
        label: None for label in links})
    assert sess["wire_bytes"] == {"bb": None, "five_g": None}
