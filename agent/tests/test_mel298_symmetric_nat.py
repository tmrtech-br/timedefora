"""MEL-298: aviso cedo e sem repetição inútil quando todas as redes têm NAT simétrico (offline)."""
import logging
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from consoleagent import identity, links  # noqa: E402
from consoleagent.links import LinkError  # noqa: E402
from consoleagent.config import AgentConfig  # noqa: E402
from consoleagent.runtime import ConsoleRuntime, Deps, Job, Target  # noqa: E402
from remoteplay.psn import connection  # noqa: E402
from remoteplay.remote.holepunch import PunchFailed  # noqa: E402

OFFER = SimpleNamespace(request={'connRequest': {}})


def _paths(kinds):
    return [(SimpleNamespace(nat_kind=k), ()) for k in kinds]


async def _run(monkeypatch, kinds, fail_all=True):
    progress = []

    @asynccontextmanager
    async def networks(**kwargs):
        yield _paths(kinds)

    @asynccontextmanager
    async def candidates(*args, **kwargs):
        yield kwargs['network'][0], {'connRequest': {}}

    async def select(udp, *args):
        raise PunchFailed(reason='symmetric_nat' if udp.nat_kind == 'symmetric' else 'udp_blocked')

    from remoteplay.psn import network
    monkeypatch.setattr(network, 'open_networks', networks)
    monkeypatch.setattr(connection, 'open_control_candidates', candidates)
    monkeypatch.setattr(connection, 'select_control_candidate', select)
    err = None
    try:
        async with connection._open_udp_path(None, None, None, 'PS5', None, OFFER,
                                             lambda *a: progress.append(a)):
            pass
    except PunchFailed as e:
        err = e
    return err, progress


@pytest.mark.asyncio
async def test_all_symmetric_warns_early_and_flags_error(monkeypatch):
    err, progress = await _run(monkeypatch, ['symmetric', 'symmetric'])
    assert progress[0][0] == 'network_symmetric'            # aviso antes de qualquer tentativa UDP
    assert err.all_symmetric and err.reason == 'symmetric_nat'
    assert 'outra rede' in err.safe_message and 'Public' in err.safe_message


@pytest.mark.asyncio
@pytest.mark.parametrize('kinds', [['stable'], ['unknown'], ['stable', 'symmetric'],
                                   ['unknown', 'symmetric'], ['symmetric', 'unknown']])
async def test_not_all_symmetric_keeps_old_flow(monkeypatch, kinds):
    err, progress = await _run(monkeypatch, kinds)
    assert not any(p[0] == 'network_symmetric' for p in progress)
    assert not getattr(err, 'all_symmetric', False)


def test_helper_requires_proven_symmetry_everywhere():
    f = connection.all_networks_symmetric
    assert f(_paths(['symmetric'])) and f(_paths(['symmetric', 'symmetric']))
    assert not f([]) and not f([None]) and not f(_paths(['unknown'])) and not f(_paths(['symmetric', 'unknown']))


def test_error_copy_is_non_retryable_and_safe():
    src = PunchFailed('segredo 192.168.1.2 HotelWifi', reason='symmetric_nat', all_symmetric=True)
    with pytest.raises(LinkError) as raised:
        identity.transport_failure(src)
    assert raised.value.all_symmetric and raised.value.retryable is False
    text = str(raised.value)
    assert 'segredo' not in text and '192.168' not in text and 'HotelWifi' not in text
    assert links._safe_psn_network_message(raised.value) == text
    plain = PunchFailed(reason='symmetric_nat')
    with pytest.raises(LinkError) as raised2:
        identity.transport_failure(plain)
    assert raised2.value.all_symmetric is False and raised2.value.retryable is True


def test_all_symmetric_flag_ignored_for_other_reasons():
    assert PunchFailed(reason='udp_blocked', all_symmetric=True).all_symmetric is False


def test_log_has_no_network_data(caplog):
    err = PunchFailed('10.0.0.5 SSID', stage='media_udp', reason='symmetric_nat', all_symmetric=True)
    with caplog.at_level(logging.WARNING):
        links._log_psn_end_safe(SimpleNamespace(cancelled=lambda: False, exception=lambda: err))
    assert 'motivo=symmetric_nat' in caplog.text and '10.0.0.5' not in caplog.text and 'SSID' not in caplog.text


def cfg(**kw):
    return AgentConfig(api_url='http://127.0.0.1:8000', agent_token='a', api_to_agent_token='t', **kw)


def psn_target():
    return Target(console_id='c1', route='internet_psn', host=None, platform='PS5', identifier='ps5',
                  nickname='ps5', psn_account_id='acc')


def _ps5_target():
    t = psn_target()
    t.platform = 'PS5'
    return t


def _real_link(monkeypatch, error):
    """PsnLink real: só a abertura remota é trocada; start() e a conversão de erro (links.py) são os reais."""
    import remoteplay.psn.native as native
    monkeypatch.setattr(native, 'validate_target', lambda t: None)
    monkeypatch.setattr(links, '_rp', lambda: (None, None, object))
    monkeypatch.setattr(links, '_make_receiver', lambda *a, **k: SimpleNamespace(close=lambda: None))
    link = links.PsnLink(ps5_psn_native_enabled=True)
    calls = []

    async def fake_open(self, target):
        calls.append(1)
        raise error()

    monkeypatch.setattr(links.PsnLink, '_open_owned', fake_open)
    return link, calls


@pytest.mark.parametrize('error, retryable, symmetric', [
    (lambda: PunchFailed(reason='symmetric_nat', all_symmetric=True), False, True),
    (lambda: PunchFailed(reason='symmetric_nat'), True, False),
    (lambda: PunchFailed(reason='udp_blocked', all_symmetric=True), True, False),
    (lambda: PunchFailed(reason='udp_blocked'), True, False),
])
def test_psnlink_start_sets_retryable_from_all_symmetric(monkeypatch, error, retryable, symmetric):
    link, calls = _real_link(monkeypatch, error)
    try:
        with pytest.raises(LinkError) as raised:
            link.start(_ps5_target(), lambda s: None)
    finally:
        link.stop()
    assert raised.value.retryable is retryable and raised.value.all_symmetric is symmetric
    assert 'outra rede' in str(raised.value) or not symmetric


@pytest.mark.parametrize('error, starts', [
    (lambda: PunchFailed(reason='symmetric_nat', all_symmetric=True), 1),
    (lambda: PunchFailed(reason='symmetric_nat'), 3),
    (lambda: PunchFailed(reason='udp_blocked'), 3),
])
def test_runtime_with_real_psnlink_retries_only_when_not_all_symmetric(monkeypatch, error, starts):
    link, calls = _real_link(monkeypatch, error)
    rt = ConsoleRuntime(cfg(psn_connect_attempts=3), Deps(link=link, sleep=lambda s: None))
    try:
        with pytest.raises(LinkError):
            rt._bringup(_ps5_target(), Job('connect', None))
    finally:
        link.stop()
    assert len(calls) == starts


def test_message_tells_user_to_retry_if_console_was_resting():
    msg = PunchFailed(reason='symmetric_nat', all_symmetric=True).safe_message
    assert 'tente novamente' in msg and 'repouso' in msg


@pytest.mark.asyncio
async def test_ps4_has_no_network_probe_warning_or_flag(monkeypatch):
    progress = []

    @asynccontextmanager
    async def candidates(*args, **kwargs):
        assert 'network' not in kwargs                       # PS4: networks=[None]
        yield SimpleNamespace(nat_kind=None), {'connRequest': {}}

    async def select(udp, *args):
        raise PunchFailed(reason='symmetric_nat')

    from remoteplay.psn import network

    @asynccontextmanager
    async def boom(**kwargs):
        pytest.fail('PS4 não deve sondar redes')
        yield

    monkeypatch.setattr(network, 'open_networks', boom)
    monkeypatch.setattr(connection, 'open_control_candidates', candidates)
    monkeypatch.setattr(connection, 'select_control_candidate', select)
    with pytest.raises(PunchFailed) as raised:
        async with connection._open_udp_path(None, None, None, 'PS4', None, OFFER, lambda *a: progress.append(a)):
            pass
    assert not raised.value.all_symmetric
    assert not any(p[0] in ('network_symmetric', 'network_probe') for p in progress)
