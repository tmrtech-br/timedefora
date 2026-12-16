"""Resolução e diagnóstico local das flags, sem hardware nem config real."""
from types import SimpleNamespace as NS

import pytest

from consoleagent import video_quality as flags


OPTIONS = {
    'video_quality_experiment': ({'enabled': True}, {'enabled': False}),
    'controls_robust_enabled': (True, False),
    'sender_perf_counter_enabled': (True, False),
    'ps5_congestion_feedback': (True, False),
    'peer_queue_size': (1024, 0),
    'socket_rcvbuf_bytes': (262144, 0),
}
BODY = {'target': {'console_identifier': 'alias', 'console_name': 'PS5-test',
                   'console_name_unique': True}}


@pytest.mark.parametrize('option', OPTIONS)
@pytest.mark.parametrize('case', ['uuid', 'name', 'equal', 'different', 'ambiguous', 'missing', 'identifier'])
def test_resolution_matrix(option, case):
    on, off = OPTIONS[option]
    entries = {
        'uuid': {'uuid': {option: on}},
        'name': {'PS5-test': {option: on}},
        'equal': {'uuid': {option: on}, 'PS5-test': {option: on}},
        'different': {'uuid': {option: off}, 'PS5-test': {option: on}},
        'ambiguous': {'PS5-test': {option: on}},
        'missing': {},
        'identifier': {'alias': {option: off}, 'PS5-test': {option: on}},
    }[case]
    body = {'target': dict(BODY['target'], console_name_unique=case != 'ambiguous')}
    result = flags.resolve_console_flag(NS(consoles=entries), 'uuid', body, option)
    if option == 'video_quality_experiment':
        result = result.enabled
        on, off = True, False
    assert result == (on if case in ('uuid', 'name', 'equal') else off)


def test_warnings_only_identity_and_option(caplog):
    cfg = NS(consoles={
        'uuid': {'controls_robust_enabled': False, 'regist_key': 'SECRET'},
        'PS5-test': {'controls_robust_enabled': True, 'regist_key': 'OTHER-SECRET'},
        'other-console': {'controls_robust_enabled': True},
    })
    body = {'target': dict(BODY['target'], console_name_unique=False, token='TOKEN')}
    flags.validate_console_flags(cfg, 'uuid', body)
    messages = [r.message for r in caplog.records]
    assert any('alias_desconhecido' in m and 'alias' in m for m in messages)
    assert any('flag_divergente' in m and 'controls_robust_enabled' in m for m in messages)
    assert any('nome_ambiguo' in m and 'PS5-test' in m for m in messages)
    assert all(r.levelname == 'WARNING' for r in caplog.records)
    assert all(secret not in caplog.text for secret in ('SECRET', 'TOKEN', 'other-console'))


def test_matching_flags_do_not_warn(caplog):
    entry = {key: value[0] for key, value in OPTIONS.items()}
    cfg = NS(consoles={key: dict(entry) for key in ('uuid', 'alias', 'PS5-test')})
    flags.validate_console_flags(cfg, 'uuid', BODY)
    assert not caplog.records


def test_unknown_opaque_alias_is_redacted(caplog):
    flags.validate_console_flags(NS(consoles={}), 'uuid', {
        'console_identifier': 'SECRET-DUID', 'console_name': 'PS5-test'})
    assert 'SECRET-DUID' not in caplog.text
    assert 'chave_local_opaca' in caplog.text


@pytest.mark.parametrize('option', OPTIONS)
def test_divergence_for_every_option(option, caplog):
    on, off = OPTIONS[option]
    flags.validate_console_flags(NS(consoles={
        'uuid': {option: off}, 'PS5-test': {option: on}, 'alias': {},
    }), 'uuid', BODY)
    assert len(caplog.records) == 1
    assert caplog.records[0].message == f'flag_divergente chave={option} console=PS5-test'


def test_connect_validates_aliases_and_uses_shared_resolver(monkeypatch, caplog):
    from fastapi.testclient import TestClient
    from consoleagent.config import AgentConfig
    from consoleagent import server

    entry = {option: values[0] for option, values in OPTIONS.items()}
    cfg = AgentConfig('unused', 'synthetic', 'synthetic', ps5_psn_native_enabled=True,
                      consoles={'PS5-test': entry})

    class Runtime:
        def __init__(self, cfg, deps):
            self.link, self.job, self.cfg = deps.link, None, cfg

        def start_job(self, *args):
            return NS(state='ok', message='offline', step='done', data={})

    monkeypatch.setattr(server, 'ConsoleRuntime', Runtime)
    monkeypatch.setattr(server, 'PsnLink', lambda **kw: NS(kind='psn'))
    monkeypatch.setattr(server, 'target_from', lambda *args: NS())
    app = server.create_app(cfg)
    body = {'method': 'remote_play_native', 'target': dict(
        BODY['target'], route='internet_psn', platform_code='PS5',
        ps5_association={'contract': 'synthetic'}, psn_account_id='synthetic')}
    with TestClient(app) as client:
        for _ in range(2):
            caplog.clear()
            response = client.post('/v1/consoles/uuid/connect', json=body,
                                   headers={'Authorization': 'Bearer synthetic'})
            assert response.status_code == 200 and response.json()['ok']
            assert any('alias_desconhecido' in r.message for r in caplog.records)
    link = app.state.runtimes['uuid'].link
    for option, (on, _) in OPTIONS.items():
        applied = getattr(link, option)
        assert (applied.enabled if option == 'video_quality_experiment' else applied) == (
            True if option == 'video_quality_experiment' else on)
