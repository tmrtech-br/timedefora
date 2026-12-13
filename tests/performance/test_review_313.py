"""Offline regressions for independent review #313; no destination is contacted."""
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import psutil
import pytest

from test_runner_thresholds import _stage, _report, _mock_runner
from config.settings import PerfConfig
from helpers import safety, metrics
from load import run_load


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "[::1]"])
def test_313_reserved_port(host):
    with pytest.raises(safety.SafetyError, match="8000"):
        safety.assert_safe_target_url(f"http://{host}:8000", check_dns=False)
    assert safety.assert_safe_target_url(f"http://{host}:55493", check_dns=False)


@pytest.mark.parametrize("suite,name,role", [
    ("load", "baseline", "intentional_stress"),
    ("soak", "baseline", "intentional_stress"),
    ("stress", "recovery", "intentional_stress"),
    ("spike", "pre_spike", "intentional_stress"),
    ("load", "baseline", "recovery"),
    ("stress", "stress_10", "unknown"),
])
def test_313_incompatible_role(suite, name, role):
    stage = _stage(name, p95_ms=700, p99_ms=1400)
    stage["role"] = role
    result = metrics.evaluate_suite_report(suite, _report(suite, [stage]), PerfConfig())
    assert result["exit_code"] != 0
    assert result["stages"][0]["status"] == "invalid_metrics"
    assert any("incompatível" in reason for reason in result["stages"][0]["reasons"])


@pytest.mark.parametrize("suite,name,role", [
    ("load", "baseline", "nominal"),
    ("stress", "stress_10", "intentional_stress"),
    ("spike", "spike_peak", "intentional_stress"),
    ("stress", "recovery", "recovery"),
])
def test_313_compatible_explicit_role(suite, name, role):
    stage = _stage(name)
    stage["role"] = role
    result = metrics._evaluate_stage(suite, stage, PerfConfig())
    assert result["passed"] is True
    assert result["role"] == role


def test_313_role_cli_nonzero(monkeypatch):
    stage = _stage("baseline", p95_ms=700, p99_ms=1400)
    stage["role"] = "intentional_stress"
    assert _mock_runner(monkeypatch, run_load, ["run_load.py"], _report("load", [stage])) != 0


@pytest.mark.parametrize("listener_pid,target_parents,listener_parents,accepted", [
    (101, [], [], True), (202, [], [101], True), (202, [202], [], True),
    (202, [], [], False), (202, [1], [1], False),
])
def test_313_pid_listener_binding(monkeypatch, listener_pid, target_parents, listener_parents, accepted):
    class Proc:
        def __init__(self, pid): self.pid = pid
        def parents(self):
            return [SimpleNamespace(pid=p) for p in (target_parents if self.pid == 101 else listener_parents)]
    inspected = []
    monkeypatch.setattr(psutil, "Process", Proc)
    monkeypatch.setattr(safety, "_validate_target_process", lambda p: inspected.append(p.pid) or {"pid": p.pid})
    calls = []
    def connections(**kwargs):
        calls.append(True)
        return [SimpleNamespace(status=psutil.CONN_LISTEN, laddr=SimpleNamespace(ip="127.0.0.1", port=55493), pid=listener_pid)]
    monkeypatch.setattr(psutil, "net_connections", connections)
    if accepted:
        result = safety.verify_qa_process_identity("http://127.0.0.1:55493", target_pid=101)
        assert result["target_process"]["pid"] == listener_pid
        assert listener_pid in inspected
    else:
        with pytest.raises(safety.SafetyError, match="listener"):
            safety.verify_qa_process_identity("http://127.0.0.1:55493", target_pid=101)
    assert calls


def test_313_pid_does_not_bypass_missing_listener(monkeypatch):
    monkeypatch.setattr(psutil, "Process", lambda pid: SimpleNamespace(pid=pid))
    monkeypatch.setattr(safety, "_validate_target_process", lambda p: {"pid": p.pid})
    monkeypatch.setattr(psutil, "net_connections", lambda **kwargs: [])
    with pytest.raises(safety.SafetyError, match="listener"):
        safety.verify_qa_process_identity("http://127.0.0.1:55493", target_pid=101, require_listener=False)


@pytest.mark.parametrize("url,db", [
    ("http://127.0.0.1:8000", "postgresql://user@127.0.0.1:55492/perf_test"),
    ("http://127.0.0.1:55493", "postgresql://user@192.0.2.10/perf_test"),
    ("http://127.0.0.1:55493", "postgresql://user@127.0.0.1:55492/perf_test"),
])
def test_313_k6_no_unattested_transport(url, db):
    source = Path(__file__).with_name("load").joinpath("k6_load.js")
    script = r"""
const fs = require('fs'), vm = require('vm');
const src = fs.readFileSync(process.argv[1], 'utf8').replace(/^import .*;$/gm, '').replace(/export const /g, 'const ').replace('export default function ()', 'function runIteration()');
let calls = 0, blocked = false;
try {
  vm.runInNewContext(src + ';runIteration();', {
    __ENV: JSON.parse(process.argv[2]),
    http: {get: () => {calls++; return {status:200}}}, check:()=>true, sleep:()=>{}
  });
} catch (err) { blocked = /BLOQUEADO/.test(String(err)); }
console.log(JSON.stringify({calls, blocked}));
"""
    env = dict(PERF_QA_OPT_IN="1", APP_ENV="test", PAYMENT_PROVIDER="simulated", EMAIL_PROVIDER="dev",
               PERF_BASE_URL=url, PERF_FRONTEND_URL="http://127.0.0.1:55494", PERF_DATABASE_URL=db)
    result = subprocess.run(["node", "-e", script, str(source), json.dumps(env)], capture_output=True, text=True, check=True)
    assert json.loads(result.stdout) == {"calls": 0, "blocked": True}


@pytest.mark.parametrize("address", ["127.0.0.2", "::"])
def test_313_pid_requires_destination_address(monkeypatch, address):
    monkeypatch.setattr(psutil, "Process", lambda pid: SimpleNamespace(pid=pid))
    monkeypatch.setattr(safety, "_validate_target_process", lambda p: {"pid": p.pid})
    monkeypatch.setattr(psutil, "net_connections", lambda **kw: [SimpleNamespace(
        status=psutil.CONN_LISTEN, pid=101, laddr=SimpleNamespace(ip=address, port=55493))])
    with pytest.raises(safety.SafetyError, match="listener"):
        safety.verify_qa_process_identity("http://127.0.0.1:55493", target_pid=101)


def test_313_pid_cannot_bypass_enumeration_denied(monkeypatch):
    monkeypatch.setattr(psutil, "Process", lambda pid: SimpleNamespace(pid=pid))
    monkeypatch.setattr(safety, "_validate_target_process", lambda p: {"pid": p.pid})
    def denied(**kw): raise psutil.AccessDenied()
    monkeypatch.setattr(psutil, "net_connections", denied)
    with pytest.raises(safety.SafetyError, match="listeners"):
        safety.verify_qa_process_identity("http://127.0.0.1:55493", target_pid=101)
