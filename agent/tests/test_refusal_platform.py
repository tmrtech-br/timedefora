from types import SimpleNamespace

import pytest

from consoleagent import links
from consoleagent.links import DirectLink, LinkError, _REFUSALS, _explain_refusal


@pytest.mark.parametrize('reason', list(_REFUSALS))
def test_explain_refusal_ps5(reason):
    msg = _explain_refusal(reason, 'PS5')
    assert 'PS5' in msg
    assert 'PS4' not in msg


@pytest.mark.parametrize('reason', list(_REFUSALS))
def test_explain_refusal_ps4(reason):
    msg = _explain_refusal(reason, 'PS4')
    assert 'PS4' in msg
    assert 'PS5' not in msg


@pytest.mark.parametrize('platform', [None, '', 'Xbox', 'unknown'])
@pytest.mark.parametrize('reason', list(_REFUSALS))
def test_explain_refusal_unknown_platform_uses_console(platform, reason):
    msg = _explain_refusal(reason, platform)
    assert 'console' in msg
    assert 'PS4' not in msg
    assert 'PS5' not in msg


@pytest.mark.parametrize('platform', ['PS5', 'PS4', None, ''])
def test_explain_refusal_unknown_reason_returns_reason(platform):
    reason = 'Unexpected host error'
    assert _explain_refusal(reason, platform) == reason


@pytest.mark.parametrize('run_results,expected_prefix', [
    ([False, None], 'O console recusou a conexão: '),
    ([True, False, None], 'A sessão não ficou pronta no prazo: '),
])
def test_direct_link_start_refusal_uses_target_platform(monkeypatch, run_results, expected_prefix):
    link = DirectLink()
    session = SimpleNamespace(error='Another Remote Play session is connected to host')
    dev = SimpleNamespace(
        is_on=True,
        host_type='PS5',
        host_name='PS5-Sala',
        create_session=lambda *args, **kwargs: session,
        connect=lambda: None,
        async_wait_for_session=lambda timeout: None,
    )
    target = SimpleNamespace(
        host='192.168.1.50',
        platform='PS5',
        resolution='720p',
        fps=30,
        codec='h264',
    )

    monkeypatch.setattr(links.identity, 'enabled', lambda _t: False)
    monkeypatch.setattr(links, '_rp', lambda: (None, None, lambda: None))
    monkeypatch.setattr(links, 'load_profiles', lambda: None)
    monkeypatch.setattr(links, '_make_receiver', lambda *args, **kwargs: None)
    monkeypatch.setattr(links, '_shutdown_device', lambda d: None)
    monkeypatch.setattr(link, '_device', lambda host: dev)
    monkeypatch.setattr(link, '_user_for', lambda d, t, p: 'user1')
    results = list(run_results)
    monkeypatch.setattr(link, '_run', lambda coro, timeout: results.pop(0))

    with pytest.raises(LinkError) as exc_info:
        link.start(target)

    msg = str(exc_info.value)
    assert msg.startswith(expected_prefix)
    assert 'PS5' in msg
    assert 'PS4' not in msg
