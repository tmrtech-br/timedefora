import asyncio
from types import SimpleNamespace

import pytest

from consoleagent.config import AgentConfig
from consoleagent.ps5_psn_bench import Report, bench_target, reversible_button


def test_bench_needs_explicit_local_configuration():
    cfg = AgentConfig('unused','synthetic','synthetic')
    with pytest.raises(ValueError): bench_target(cfg, 'bench')
    cfg.ps5_psn_native_enabled = True
    cfg.consoles = {'bench': {'platform':'PS5','psn_device_uid':'ab'*32,'psn_account_id':'record'}}
    assert bench_target(cfg, 'bench').psn_device_uid == 'ab'*32


def test_report_never_prints_supplied_data(capsys):
    r = Report()
    r('control_udp', 'token=SECRET account=42 ip=192.0.2.10', 'ab'*32)
    r('unknown SECRET', 'SECRET')
    output = capsys.readouterr().out
    for secret in ('SECRET', '42', '192.0.2.10', 'abab'):
        assert secret not in output
    assert 'candidatos' in output


@pytest.mark.asyncio
async def test_button_releases_even_on_cancel():
    calls = []
    class Controller:
        def button(self, name, action): calls.append((name,action))
    task = asyncio.create_task(reversible_button(Controller(), hold=60))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError): await task
    assert calls == [('PS','press'),('PS','release')]


def test_cli_error_does_not_print_exception_or_logs(monkeypatch,capsys):
    import logging
    from consoleagent import ps5_psn_bench as b
    previous=logging.root.manager.disable
    monkeypatch.setattr(b,'load',lambda path:object())
    monkeypatch.setattr(b,'bench_target',lambda *a:object())
    async def fail(*a,**kw):
        logging.getLogger('httpx').critical('SECRET-TOKEN 192.0.2.10')
        raise ValueError('SECRET-KEY account=42 duid='+ 'ab'*32)
    monkeypatch.setattr(b,'run',fail)
    try:
        assert b.main(['--config','unused','--console','unused'])==1
        output=capsys.readouterr()
        assert 'SECRET' not in output.out+output.err
        assert '192.0.2' not in output.out+output.err
        assert 'abab' not in output.out+output.err
    finally:
        logging.disable(previous)
