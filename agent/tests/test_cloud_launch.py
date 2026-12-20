"""Etapa 1: HTTP em memória, relógio e disco temporários; nenhum console/Sony."""
import base64
import json
import logging
import socket
import time
from types import SimpleNamespace

import httpx
import pytest

from consoleagent.cloud_launch import CloudLauncher, CloudLaunchError
from consoleagent.presence import Presence
from consoleagent.presence_app import AppClient
from remoteplay.psn.accounts import PsnAccountStore


TITLE, DUID = 'PPSA12345', 'console-ficticio-123456'


def test_card355_missing_binding_reports_reason_without_sending(rig):
    messages = []
    result = rig.launcher(duid='').open(TITLE, reservation_id='test', authorized=lambda: True,
                                      observe=lambda: None, progress=messages.append)
    assert result is None
    assert not rig.calls
    assert len(messages) == 1
    assert 'sem vínculo confirmado' in messages[0]


class Protector:
    def encrypt(self, value):
        return value

    decrypt = encrypt


class Clock:
    now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('Rede real proibida nesta suíte')
    # asyncio no Windows usa socketpair local para acordar o event loop.
    # Bloquear o transporte HTTP real não interfere nessa infraestrutura.
    monkeypatch.setattr(httpx.HTTPTransport, 'handle_request', forbidden)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, 'handle_async_request', forbidden)
    monkeypatch.setattr(socket, 'create_connection', forbidden)
    monkeypatch.setattr(socket.socket, 'sendto', forbidden)


@pytest.fixture
def rig(tmp_path):
    clock, calls = Clock(), []
    app = PsnAccountStore(tmp_path / 'app', Protector())
    remote = PsnAccountStore(tmp_path / 'remote', Protector())
    account = base64.b64encode((123456).to_bytes(8, 'little')).decode()
    remote.upsert('record', 'fake', account_id=account, status='linked')
    app.upsert('record', 'fake', account_id=account, status='linked',
               access_token='fake-access', refresh_token='fake-refresh', expires_at=time.time()+3600)
    settings = dict(inventory=[TITLE], command='completed', post=200, get=200,
                    command_id='command-12345', status_id='command-12345', result='success')

    def handler(request):
        calls.append(request)
        if request.method == 'POST':
            if settings['post'] == 'timeout':
                raise httpx.ReadTimeout('fake-access', request=request)
            return httpx.Response(settings['post'], json={'commandId': settings['command_id']})
        if request.url.path.endswith('/clients'):
            inventory = settings['inventory']
            data = {} if inventory is None else {'installedTitles': {'titles': [{'npTitleId': t} for t in inventory]}}
            return httpx.Response(settings['get'], json={'clients': [dict(duid=DUID, platform='PS5', systemData=data)]})
        return httpx.Response(settings['get'], json={'commands': [{
            'commandId': settings['status_id'], 'commandStatus': settings['command'],
            'commandResult': settings['result']}]})

    client = AppClient('record', app, remote, transport=httpx.MockTransport(handler), clock=clock, sleep=clock.sleep)
    def launcher(**kwargs):
        return CloudLauncher(client, kwargs.pop('duid', DUID), journal_dir=tmp_path / 'journal',
                             clock=clock, wall_clock=clock, sleep=clock.sleep, **kwargs)
    return SimpleNamespace(clock=clock, calls=calls, settings=settings, client=client,
                           app=app, remote=remote, launcher=launcher, root=tmp_path / 'journal')


def good():
    return Presence(True, TITLE, 'Jogo fictício', 'psn_app')


def tempo_events(caplog):
    records = [r for r in caplog.records if r.getMessage().startswith('ps5_cloud_tempo ')]
    assert all(r.levelno == logging.INFO and '\n' not in r.getMessage() for r in records)
    return [dict(field.split('=', 1) for field in r.getMessage().split()[1:]) for r in records]


def test_tempo_success_measures_send_states_and_first_presence(rig, caplog):
    caplog.set_level(logging.INFO, logger='consoleagent.cloud_launch')
    rig.clock.now = 100
    original = rig.client._transport.handler
    states = iter(['pending', 'pending', 'running', 'completed'])

    def handler(request):
        if request.method == 'POST':
            rig.clock.sleep(3)
        elif request.url.path.endswith('/commands'):
            rig.settings['command'] = next(states)
        return original(request)

    rig.client._transport = httpx.MockTransport(handler)
    assert run(rig, observe=lambda: good() if rig.clock.now >= 113 else None).title_id == TITLE
    events = tempo_events(caplog)
    assert [e['evento'] for e in events] == ['envio', 'estado', 'estado', 'estado', 'presenca', 'fim']
    assert [float(e['decorrido_s']) for e in events] == [3, 3, 7, 9, 13, 15]
    assert [e['estado'] for e in events if e['evento'] == 'estado'] == ['pending', 'running', 'completed']
    assert all(e['http'] == '200' for e in events if e['evento'] in {'envio', 'estado'})
    assert events[-1]['resultado'] == 'confirmado' and events[-1]['motivo'] == 'confirmed'
    row = json.loads(next(rig.root.glob('*.json')).read_text())
    assert {e['operation_id'] for e in events} == {row['operation_id']}
    assert len(posts(rig)) == 1
    assert len([r for r in rig.calls if r.url.path.endswith('/commands')]) == 5


@pytest.mark.parametrize('completed', [False, True])
def test_tempo_cancellation_keeps_last_known_state(rig, caplog, completed):
    caplog.set_level(logging.INFO, logger='consoleagent.cloud_launch')
    rig.settings['command'] = 'completed' if completed else 'running'

    def observe():
        if rig.clock.now >= 2:
            raise KeyboardInterrupt('fake-access private-account-title')
        return None

    with pytest.raises(KeyboardInterrupt):
        run(rig, observe=observe)
    events = tempo_events(caplog)
    assert [e['evento'] for e in events] == ['envio', 'estado', 'fim']
    assert events[-1]['estado'] == rig.settings['command']
    assert events[-1]['resultado'] == 'cancelado' and events[-1]['motivo'] == 'cancelled'
    assert float(events[-1]['decorrido_s']) == 2
    assert json.loads(next(rig.root.glob('*.json')).read_text())['state'] == 'inconclusive'


def test_tempo_command_failure(rig, caplog):
    caplog.set_level(logging.INFO, logger='consoleagent.cloud_launch')
    rig.settings.update(command='failed', result='failure')
    with pytest.raises(CloudLaunchError, match='command_failed'):
        run(rig)
    events = tempo_events(caplog)
    assert [e['evento'] for e in events] == ['envio', 'estado', 'fim']
    assert events[-1]['resultado'] == 'falhou' and events[-1]['motivo'] == 'command_failed'
    assert events[-1]['estado'] == 'failed' and events[1]['http'] == '200'


def test_tempo_cancellation_after_unavailable_status_keeps_known_state(rig, caplog):
    caplog.set_level(logging.INFO, logger='consoleagent.cloud_launch')
    rig.settings['command'] = 'running'

    def observe():
        if rig.clock.now >= 2:
            raise KeyboardInterrupt()
        rig.settings['get'] = 503
        return None

    with pytest.raises(KeyboardInterrupt):
        run(rig, observe=observe)
    events = tempo_events(caplog)
    assert [e['estado'] for e in events if e['evento'] == 'estado'] == ['running', 'unknown']
    assert events[-2]['http'] == '503'
    assert events[-1]['estado'] == 'running' and events[-1]['resultado'] == 'cancelado'


def test_tempo_presence_before_completed_is_logged_only_once(rig, caplog):
    caplog.set_level(logging.INFO, logger='consoleagent.cloud_launch')
    rig.settings['command'] = 'running'

    def observe():
        if rig.clock.now >= 2:
            rig.settings['command'] = 'completed'
        return good()

    run(rig, observe=observe)
    events = tempo_events(caplog)
    assert [float(e['decorrido_s']) for e in events if e['evento'] == 'presenca'] == [0]
    assert [float(e['decorrido_s']) for e in events if e['evento'] == 'estado'] == [0, 4]
    assert float(events[-1]['decorrido_s']) == 6


@pytest.mark.parametrize('scenario', ['success', 'unknown', 'timeout', 'refused'])
def test_tempo_never_logs_account_or_network_data(rig, caplog, scenario):
    caplog.set_level(logging.INFO, logger='consoleagent.cloud_launch')
    if scenario == 'unknown':
        rig.settings['command'] = 'private-account-title\nfake-access'
    elif scenario == 'timeout':
        rig.settings['post'] = 'timeout'
    elif scenario == 'refused':
        rig.settings['post'] = 503
    if scenario == 'success':
        run(rig)
    else:
        with pytest.raises(CloudLaunchError):
            run(rig)
    events = tempo_events(caplog)
    assert events and events[-1]['evento'] == 'fim'
    if scenario in {'timeout', 'refused'}:
        assert events[-1]['motivo'] == 'submission_unknown'
    assert all(secret not in caplog.text for secret in (
        DUID, TITLE, 'Jogo fictício', 'fake-access', 'fake-refresh', 'command-12345',
        'commandId', 'private-account-title'))


@pytest.mark.parametrize('detect', [False, True])
@pytest.mark.parametrize('lines', [
    ['Configurações de exibição',
     'Vamos fazer alguns ajustes com base na sua televisão e na luz ambiente.',
     'Fique em frente à televisão...', 'Iniciar', 'Selecionar'],
    ['Configurações', 'Settings', 'Confirmar', 'Confirm', 'Cancelar', 'Cancel'],
])
def test_cloud_accepts_game_setup_after_matching_presence(runtime_rig, rig, monkeypatch, detect, lines):
    r = runtime_rig
    if detect:
        r.job.reservation_id = ''
        r.game.update(detect=True, force=True)
    monkeypatch.setattr(r.vision, 'read_text', lambda *a: lines)
    r.runtime._open_game(r.target, r.job, r.game)
    assert r.job.data['title_id'] == TITLE
    assert len(posts(rig)) == 1


@pytest.mark.parametrize('lines', [
    'PlayStation Store',
    'Licença', 'License', 'Biblioteca', 'Game library', 'Selecionar perfil',
    'Switch user', 'Quem está usando este controle?', 'Desligar', 'Turn off',
    'Modo de repouso', 'Centro de controle', 'Central de controle', 'Control center',
    'Jogador se conectou pelo uso remoto.', 'Menu do PS5',
    ['Troféus', 'Configurações', 'Energia'],
])
def test_cloud_still_rejects_system_signals(runtime_rig, monkeypatch, lines):
    from consoleagent.standard_flow import ps5_cloud_observation
    r = runtime_rig
    lines = [lines] if isinstance(lines, str) else lines
    monkeypatch.setattr(r.vision, 'read_text', lambda *a: [*lines, 'Confirmar', 'Cancelar'])
    assert ps5_cloud_observation(SimpleNamespace(read=good), TITLE, 'Jogo fictício',
                                 lambda: r.frame.image, lambda: True) is None


def test_cloud_filter_preserves_home_policy_and_ps4_classification():
    from consoleagent.vision import PS5_HOME_BLOCKED
    from consoleagent.screen_guard import classify_screen
    lines = ['Configurações de exibição', 'Iniciar', 'Selecionar']
    assert {'configuracoes', 'settings', 'confirmar', 'confirm', 'cancelar', 'cancel'} <= set(PS5_HOME_BLOCKED)
    assert classify_screen(lines, 'Jogo fictício') == 'TELA_DE_SISTEMA'
    assert classify_screen(lines, 'Jogo fictício', platform='PS5') == 'DESCONHECIDA'


def test_cloud_failure_is_plain_portuguese_with_local_deadline(runtime_rig):
    from datetime import datetime, timezone
    from consoleagent.runtime import Fail
    r = runtime_rig
    until = datetime(2026, 12, 5, 1, 10, tzinfo=timezone.utc)
    error = CloudLaunchError('unconfirmed', sent=True, blocked_until=until.timestamp())
    with pytest.raises(Fail) as failure:
        r.runtime._cloud_failure(r.job, error)
    message = str(failure.value)
    assert 'Não foi possível confirmar se o jogo abriu' in message
    assert 'A equipe deve verificar a tela do console' in message
    assert until.astimezone().strftime('%d/%m/%Y às %H:%M') in message
    assert 'horário local' in message
    assert 'unconfirmed' not in message and until.isoformat() not in message
    assert r.job.data['cloud_launch'] == 'unconfirmed'
    assert r.job.data['cloud_blocked_until'] == until.timestamp()


@pytest.mark.parametrize('reason', ['presenca', 'offline', 'titulo_divergente', 'sem_nome',
                                  'frame', 'tela_home', 'palavra_bloqueada', 'perfil'])
def test_observation_reports_only_fixed_reason(runtime_rig, monkeypatch, reason, caplog):
    from consoleagent.standard_flow import ps5_cloud_observation
    r = runtime_rig
    presence = good()
    if reason == 'presenca':
        presence = None
    elif reason == 'offline':
        presence.online = False
    elif reason == 'titulo_divergente':
        presence.title_id = 'PPSA99999'
    elif reason == 'sem_nome':
        presence.title_name = ''
    monkeypatch.setattr(r.vision, 'ps5_screen', lambda *a: 'home' if reason == 'tela_home' else 'other')
    monkeypatch.setattr(r.vision, 'read_text', lambda *a: ['licença SEGREDO-OCR'] if reason == 'palavra_bloqueada' else [])
    rejected = []
    with caplog.at_level('INFO'):
        result = ps5_cloud_observation(SimpleNamespace(read=lambda: presence), TITLE, 'SEGREDO-TITULO',
            lambda: r.frame.image, lambda: reason != 'frame', require_name=True,
            safe_screen=reason == 'perfil', verify_profile=lambda: False,
            diagnostic=lambda code, image: rejected.append(code))
    assert rejected == [reason]
    assert result is None or (reason == 'titulo_divergente' and result.title_id != TITLE)
    assert f'motivo={reason}' in caplog.text
    assert all(secret not in caplog.text for secret in [TITLE, DUID, 'SEGREDO-OCR', 'SEGREDO-TITULO'])


def test_quarantine_has_deadline_on_initial_failure_and_refusal(rig, caplog):
    with pytest.raises(CloudLaunchError) as first:
        run(rig, observe=lambda: None)
    assert first.value.blocked_until == 660
    with pytest.raises(CloudLaunchError) as refused:
        rig.launcher().check_pending()
    assert refused.value.blocked_until == 660
    assert 'motivo=pending' in caplog.text and 'blocked_until=660' in caplog.text
    assert all(secret not in caplog.text for secret in [DUID, TITLE, 'reservation-1', 'fake-access'])
    assert len(posts(rig)) == 1


def test_runtime_quarantine_exports_deadline_and_saves_diagnostic(runtime_rig, rig, monkeypatch, tmp_path):
    from consoleagent.runtime import Fail
    r = runtime_rig
    monkeypatch.setattr(r.vision, 'read_text', lambda *a: ['licença SEGREDO-OCR'])
    monkeypatch.setattr(r.runtime, '_save_cloud_diagnostic', lambda reason, image: image.save(tmp_path / f'{reason}.png'))
    with pytest.raises(Fail, match='tentativas automáticas estão suspensas'):
        r.runtime._open_game(r.target, r.job, r.game)
    assert r.job.data['cloud_blocked_until'] == 660
    assert (tmp_path / 'palavra_bloqueada.png').is_file()
    with pytest.raises(Fail):
        r.runtime._cloud_preflight(r.target, r.job, r.game)
    assert r.job.data['cloud_blocked_until'] == 660
    assert len(posts(rig)) == 1


@pytest.mark.parametrize('stage', ['read', 'screen', 'ocr', 'profile'])
def test_observation_exception_never_logs_raw_data(runtime_rig, monkeypatch, caplog, stage):
    from consoleagent.standard_flow import ps5_cloud_observation
    r = runtime_rig
    def broken(*a):
        raise RuntimeError('SEGREDO-OCR fake-access account-123')
    if stage == 'ocr':
        monkeypatch.setattr(r.vision, 'read_text', broken)
    rejected = []
    with caplog.at_level('INFO'):
        assert ps5_cloud_observation(SimpleNamespace(read=broken if stage == 'read' else good),
            TITLE, 'Jogo', broken if stage == 'screen' else lambda: r.frame.image, lambda: True,
            safe_screen=True, verify_profile=broken if stage == 'profile' else lambda: True,
            diagnostic=lambda code, image: rejected.append(code)) is None
    assert rejected == [{'read': 'presenca', 'screen': 'frame', 'ocr': 'frame', 'profile': 'perfil'}[stage]]
    assert all(secret not in caplog.text for secret in ['SEGREDO-OCR', 'fake-access', 'account-123', TITLE, DUID])


def test_diagnostic_is_local_png_without_identifiers(runtime_rig, monkeypatch, tmp_path, caplog):
    from consoleagent import runtime
    monkeypatch.setattr(runtime, '__file__', str(tmp_path / 'consoleagent' / 'runtime.py'))
    with caplog.at_level('INFO'):
        runtime_rig.runtime._save_cloud_diagnostic('palavra_bloqueada', runtime_rig.frame.image)
    files = list((tmp_path / 'logs').glob('flow-*/*-cloud-palavra_bloqueada.png'))
    assert len(files) == 1
    from PIL import Image
    with Image.open(files[0]) as image:
        assert image.size == runtime_rig.frame.image.size
    assert all(secret not in str(files[0]) + caplog.text for secret in [DUID, TITLE, 'reservation-1'])


def test_diagnostic_write_failure_is_safe(runtime_rig, caplog):
    def broken(*a):
        raise OSError('secret identifier token')
    runtime_rig.runtime._save_cloud_diagnostic('frame', SimpleNamespace(save=broken))
    assert 'ps5_cloud_captura indisponivel' in caplog.text
    assert 'secret identifier token' not in caplog.text


def run(rig, observe=good, authorized=lambda: True, launcher=None):
    return (launcher or rig.launcher()).open(TITLE, reservation_id='reservation-1',
                                             authorized=authorized, observe=observe)


def posts(rig):
    return [r for r in rig.calls if r.method == 'POST']


@pytest.mark.parametrize('reservation_id', ['reservation-1', 'other-reservation'])
@pytest.mark.parametrize('confirmed', [True, False])
def test_explicit_release_allows_exactly_one_new_cloud_submission(rig, monkeypatch, reservation_id, confirmed):
    from consoleagent import cloud_launch
    monkeypatch.setattr(cloud_launch, 'JOURNAL_DIR', rig.root)
    monkeypatch.setattr(cloud_launch, 'time', SimpleNamespace(time=rig.clock))
    with pytest.raises(CloudLaunchError):
        run(rig, observe=lambda: None)
    assert len(posts(rig)) == 1
    with pytest.raises(CloudLaunchError, match='pending'):
        rig.launcher().open(TITLE, reservation_id=reservation_id, authorized=lambda: True, observe=good)
    assert len(posts(rig)) == 1
    status = cloud_launch.suspension(DUID)
    assert status['active'] is True
    assert cloud_launch.suspension(DUID, expected=status, request_id='explicit-release')['released']
    assert len(posts(rig)) == 1  # a liberação em si não envia nada
    launcher = rig.launcher()
    if confirmed:
        assert launcher.open(TITLE, reservation_id=reservation_id, authorized=lambda: True, observe=good)
    else:
        with pytest.raises(CloudLaunchError, match='unconfirmed'):
            launcher.open(TITLE, reservation_id=reservation_id, authorized=lambda: True, observe=lambda: None)
    assert len(posts(rig)) == 2
    # Um retry/restart volta à proteção normal, sem reutilizar a liberação.
    if confirmed:
        rig.launcher().open(TITLE, reservation_id=reservation_id, authorized=lambda: True, observe=good)
    else:
        with pytest.raises(CloudLaunchError, match='pending'):
            rig.launcher().open(TITLE, reservation_id=reservation_id, authorized=lambda: True, observe=good)
    assert len(posts(rig)) == 2


def test_real_failed_command_stays_terminal_without_resubmission(rig):
    rig.settings['command'] = 'failed'
    with pytest.raises(CloudLaunchError, match='command_failed'):
        run(rig)
    with pytest.raises(CloudLaunchError, match='command_failed'):
        run(rig, launcher=rig.launcher())
    assert len(posts(rig)) == 1


def test_completed_and_two_observations_release(rig):
    assert run(rig).title_id == TITLE
    assert len(posts(rig)) == 1
    assert json.loads(posts(rig)[0].content)['commandDetail'] == {
        'platform': 'PS5', 'duid': DUID, 'commandType': 'launchTitle', 'parameters': {'titleIds': [TITLE]}}
    assert rig.clock.now >= 2
    assert all('fake-access' not in p.read_text() for p in rig.root.glob('*.json'))


@pytest.mark.parametrize('inventory', [None, []])
def test_inventory_unavailable_or_empty_allows_fallback_without_post(rig, inventory):
    rig.settings['inventory'] = inventory
    assert run(rig) is None
    assert not posts(rig)


def test_nonempty_inventory_without_title_fails_without_fallback(rig):
    rig.settings['inventory'] = ['PPSA99999']
    with pytest.raises(CloudLaunchError, match='not_installed'):
        run(rig)
    assert not posts(rig)


@pytest.mark.parametrize('status', [401, 403, 429, 500])
def test_get_refused_allows_fallback(rig, status):
    rig.settings['get'] = status
    assert run(rig) is None
    assert not posts(rig)


def test_missing_duid_does_not_pick_only_console(rig):
    assert run(rig, launcher=rig.launcher(duid='')) is None
    assert not rig.calls


def test_wrong_duid_does_not_pick_first_console(rig):
    assert run(rig, launcher=rig.launcher(duid='different-console')) is None
    assert not posts(rig)


@pytest.mark.parametrize('kind', ['timeout', 401, 403, 429, 500])
def test_post_uncertain_never_falls_back_and_survives_restart(rig, kind):
    rig.settings['post'] = kind
    with pytest.raises(CloudLaunchError):
        run(rig)
    with pytest.raises(CloudLaunchError, match='pending'):
        run(rig, launcher=rig.launcher())
    assert len(posts(rig)) == 1


@pytest.mark.parametrize('state,result,status_id', [
    ('executing', '', 'command-12345'), ('completed', 'unknown', 'command-12345'),
    ('completed', 'success', 'other-command'), ('unexpected', '', 'command-12345')])
def test_unknown_status_observes_for_sixty_seconds_and_blocks(rig, state, result, status_id):
    rig.settings.update(command=state, result=result, status_id=status_id)
    with pytest.raises(CloudLaunchError):
        run(rig, observe=lambda: None)
    assert rig.clock.now >= 60
    with pytest.raises(CloudLaunchError, match='pending'):
        rig.launcher().check_pending()
    assert len(posts(rig)) == 1


def test_executing_with_presence_alone_cannot_release(rig):
    rig.settings['command'] = 'executing'
    with pytest.raises(CloudLaunchError):
        run(rig)
    assert rig.clock.now >= 60


@pytest.mark.parametrize('state,result', [('failed', 'success'), ('completed', 'failed'), ('rejected', '')])
def test_terminal_failure_does_not_release_or_fallback(rig, state, result):
    rig.settings.update(command=state, result=result)
    with pytest.raises(CloudLaunchError, match='command_failed'):
        run(rig)
    assert len(posts(rig)) == 1


def test_completed_without_safe_observation_is_not_success(rig):
    with pytest.raises(CloudLaunchError, match='unconfirmed'):
        run(rig, observe=lambda: None)
    assert rig.clock.now >= 60


def test_persistent_intent_exists_before_post(rig):
    original = rig.client._transport.handler
    def handler(request):
        if request.method == 'POST':
            row = json.loads(next(rig.root.glob('*.json')).read_text())
            assert row['state'] == 'pending' and row['title_id'] == TITLE
        return original(request)
    rig.client._transport = httpx.MockTransport(handler)
    run(rig)


def test_revoked_authorization_before_post_sends_nothing(rig):
    def allowed():
        return not rig.calls
    with pytest.raises(CloudLaunchError, match='unauthorized'):
        run(rig, authorized=allowed)
    assert not posts(rig)


def test_authorization_lost_after_post_blocks_release(rig):
    with pytest.raises(CloudLaunchError):
        run(rig, authorized=lambda: not posts(rig))
    assert len(posts(rig)) == 1


def test_configurable_quarantine_expiry(rig):
    rig.settings['post'] = 'timeout'
    with pytest.raises(CloudLaunchError):
        run(rig, launcher=rig.launcher(inconclusive_seconds=900))
    rig.clock.now = 899
    with pytest.raises(CloudLaunchError, match='pending'):
        rig.launcher().check_pending()
    rig.clock.now = 901
    rig.launcher().check_pending()


def test_corrupt_diary_fails_closed(rig):
    run(rig)
    next(rig.root.glob('*.json')).write_text('bad json')
    with pytest.raises(CloudLaunchError, match='journal'):
        rig.launcher().check_pending()


def test_shared_client_rejects_account_mismatch_without_network(rig):
    rig.app.update('record', account_id=base64.b64encode((999).to_bytes(8, 'little')).decode())
    assert run(rig) is None
    assert not rig.calls


def test_short_observation_configuration_rejected(rig):
    with pytest.raises(ValueError):
        rig.launcher(observation_seconds=59)


def test_command_id_missing_never_falls_back(rig):
    rig.settings['command_id'] = None
    with pytest.raises(CloudLaunchError, match='submission_unknown'):
        run(rig)
    assert len(posts(rig)) == 1


def test_failed_action_overrides_completed_success(rig):
    original = rig.client._transport.handler
    def handler(request):
        if request.method == 'GET' and request.url.path.endswith('/commands'):
            return httpx.Response(200, json={'commands': [{'commandId': 'command-12345',
                'commandStatus': 'completed', 'commandResult': 'success', 'actions': [{'action': 'failed'}]}]})
        return original(request)
    rig.client._transport = httpx.MockTransport(handler)
    with pytest.raises(CloudLaunchError, match='command_failed'):
        run(rig)


def test_duplicate_success_reobserves_without_new_post(rig):
    run(rig)
    run(rig, launcher=rig.launcher())
    assert len(posts(rig)) == 1


def test_wrong_presence_cannot_release(rig):
    with pytest.raises(CloudLaunchError, match='wrong_title'):
        run(rig, observe=lambda: Presence(True, 'PPSA99999'))
    assert rig.clock.now >= 60
    assert len(posts(rig)) == 1


def test_pending_blocks_even_fallback_without_title(rig):
    rig.settings['post'] = 'timeout'
    with pytest.raises(CloudLaunchError):
        run(rig)
    with pytest.raises(CloudLaunchError, match='pending'):
        rig.launcher().open('', reservation_id='other', authorized=lambda: True, observe=good)
    assert len(posts(rig)) == 1


def test_journal_disk_failure_prevents_post_and_fallback(rig, monkeypatch):
    import consoleagent.cloud_launch as cloud
    def failed(*args):
        raise OSError('fake storage error')
    monkeypatch.setattr(cloud.os, 'replace', failed)
    with pytest.raises(CloudLaunchError, match='journal_unavailable'):
        run(rig)
    assert not posts(rig)


def test_concurrent_launcher_cannot_send_while_first_observes(rig):
    attempts = []
    def observe():
        with pytest.raises(CloudLaunchError, match='pending'):
            rig.launcher().open(TITLE, reservation_id='other', authorized=lambda: True, observe=good)
        attempts.append(True)
        return good()
    run(rig, observe=observe)
    assert len(attempts) == 2 and len(posts(rig)) == 1


@pytest.fixture
def runtime_rig(rig, monkeypatch, tmp_path):
    from PIL import Image
    from consoleagent import standard_flow as flow, vision, presence_app
    from consoleagent.runtime import ConsoleRuntime, Target, Job, Deps
    from consoleagent.config import AgentConfig

    image = Image.new('L', (100, 100), 100)
    frame = SimpleNamespace(image=image, ok=True, message='mock')
    link = SimpleNamespace(kind='direct', running=True, frame=lambda: frame,
                           new_pad=lambda: pytest.fail('cloud não deve apertar botões'))
    # Garante avanco estritamente crescente sem ultrapassar time.monotonic() (Windows tem tick de 15.625ms).
    frame_stamp = [time.monotonic() - 1.0]
    link.last_video_at = frame_stamp[0]
    def live_frame():
        now = time.monotonic()
        frame_stamp[0] = min(now, frame_stamp[0] + 1e-4) if now > frame_stamp[0] else now
        link.last_video_at = frame_stamp[0]
        return frame
    link.frame = live_frame
    cfg = AgentConfig('fake', 'fake', 'fake', ps5_cloud_launch_enabled=True)
    runtime = ConsoleRuntime(cfg, Deps(link, sleep=rig.clock.sleep))
    from consoleagent import runtime as runtime_module
    monkeypatch.setattr(runtime_module, '__file__', str(tmp_path / 'consoleagent' / 'runtime.py'))
    target = Target('console-1', 'lan', 'mock', 'PS5', 'mock', 'mock',
                    psn_account_id='record', ps5_cloud_duid=DUID)
    job = Job('prepare', 'fake', reservation_id='reservation-1')
    runtime.job = job
    monkeypatch.setattr(runtime, '_cloud_launcher', lambda *a: rig.launcher())
    monkeypatch.setattr(runtime, '_evidence', lambda: 'fake-evidence')
    monkeypatch.setattr(presence_app, 'AppPresence', lambda *a: SimpleNamespace(read=good))
    monkeypatch.setattr(vision, 'read_text', lambda image: [])
    monkeypatch.setattr(vision, 'focused_name', lambda *a: '')
    monkeypatch.setattr(vision, 'ps5_screen', lambda *a: 'other')
    return SimpleNamespace(runtime=runtime, target=target, job=job, frame=frame, flow=flow, vision=vision,
                           game={'title_id': TITLE, 'title': 'Jogo fictício', 'slug': 'fake', 'reservation_id': 'reservation-1'})


@pytest.mark.parametrize('detect', [False, True])
def test_runtime_prepares_and_recognizes_via_cloud(rig, runtime_rig, detect):
    r = runtime_rig
    if detect:
        r.job.reservation_id = ''
        r.game.update(detect=True, force=True)
    assert 'cloud PS5' in r.runtime._open_game(r.target, r.job, r.game)
    assert r.job.data['title_id'] == TITLE
    assert len(posts(rig)) == 1
    if detect:
        assert r.job.data['screenshot'] == 'fake-evidence'


def test_card355_failed_screen_fallback_explains_missing_cloud_binding(rig, runtime_rig, monkeypatch):
    from consoleagent.runtime import Fail
    r = runtime_rig
    r.target.ps5_cloud_duid = ''
    monkeypatch.setattr(r.runtime, '_cloud_launcher', lambda *args: rig.launcher(duid=''))
    monkeypatch.setattr(r.runtime, 'ensure_pad', lambda: object())
    def refused(*args, **kwargs):
        raise r.flow.PS5FlowError('Não foi possível confirmar a tela inicial de Jogos.')
    monkeypatch.setattr(r.flow, 'open_game', refused)
    with pytest.raises(Fail, match='vincule este PS5 no PlayStation App'):
        r.runtime._standard_open(r.target, r.job, r.game, 'Jogo fictício')
    assert r.job.data['cloud_binding_missing'] is True
    assert not posts(rig)


def test_disabled_runtime_uses_original_flow_only(runtime_rig, monkeypatch):
    r = runtime_rig
    r.runtime.cfg.ps5_cloud_launch_enabled = False
    monkeypatch.setattr(r.runtime, '_cloud_launcher', lambda *a: pytest.fail('flag desligada'))
    monkeypatch.setattr(r.runtime, 'ensure_pad', lambda: 'existing-pad')
    observed = []
    def legacy(*args, **kwargs):
        observed.append((args, kwargs))
        return r.flow.FlowResult(TITLE, 'Original', 'menu PS5', 1, 'original')
    monkeypatch.setattr(r.flow, 'open_game', legacy)
    assert 'menu PS5' in r.runtime._open_game(r.target, r.job, r.game)
    assert len(observed) == 1
    assert observed[0][1]['app_presence_enabled'] is False
    assert observed[0][0][0] == 'existing-pad'


def test_ps4_is_unchanged_by_cloud_flag(runtime_rig, monkeypatch):
    r = runtime_rig
    r.target.platform = 'PS4'
    monkeypatch.setattr(r.runtime, '_cloud_launcher', lambda *a: pytest.fail('PS4 não pode chamar cloud'))
    monkeypatch.setattr(r.runtime, '_standard_open', lambda *a: 'PS4 original')
    assert r.runtime._open_game(r.target, r.job, r.game) == 'PS4 original'


@pytest.mark.parametrize('mode', ['session', 'other_session', 'recovery', 'script', 'cancelled'])
def test_runtime_authorization_guards(rig, runtime_rig, mode):
    from consoleagent.runtime import Fail
    r = runtime_rig
    if mode in ('session', 'other_session'):
        r.runtime.session_id = mode
    elif mode == 'recovery':
        r.job.activation_session = 'old-session'
    elif mode == 'script':
        r.job.reservation_id = ''
        r.game['force'] = True
    else:
        r.job.cancelled.set()
    with pytest.raises(Fail):
        r.runtime._open_game(r.target, r.job, r.game)
    assert not rig.calls


def test_runtime_active_session_is_refused_even_for_cached_prepare(runtime_rig):
    r = runtime_rig
    r.runtime.session_id = 'active'
    result = r.runtime.start_job(r.target, 'prepare', r.game, wait=0)
    assert result.state == 'failed'


@pytest.mark.parametrize('inventory', [None, [], ['PPSA99999']])
def test_runtime_fallback_only_when_inventory_is_unavailable(rig, runtime_rig, monkeypatch, inventory):
    from consoleagent.runtime import Fail
    r = runtime_rig
    rig.settings['inventory'] = inventory
    legacy_calls = []
    monkeypatch.setattr(r.runtime, 'ensure_pad', lambda: 'existing-pad')
    def legacy(*args, **kwargs):
        legacy_calls.append(True)
        return r.flow.FlowResult(TITLE, 'Original', 'menu PS5', 1, 'original')
    monkeypatch.setattr(r.flow, 'open_game', legacy)
    if inventory:
        with pytest.raises(Fail, match='not_installed'):
            r.runtime._open_game(r.target, r.job, r.game)
        assert not legacy_calls
    else:
        r.runtime._open_game(r.target, r.job, r.game)
        assert legacy_calls == [True]
    assert not posts(rig)


def test_runtime_never_calls_ocr_after_uncertain_post(rig, runtime_rig, monkeypatch):
    from consoleagent.runtime import Fail
    r = runtime_rig
    rig.settings['post'] = 'timeout'
    monkeypatch.setattr(r.flow, 'open_game', lambda *a, **k: pytest.fail('fallback depois de POST'))
    with pytest.raises(Fail):
        r.runtime._open_game(r.target, r.job, r.game)
    with pytest.raises(Fail, match='tentativas automáticas estão suspensas'):
        r.runtime._open_game(r.target, r.job, r.game)
    assert r.job.data['cloud_launch'] == 'pending'
    assert len(posts(rig)) == 1


@pytest.mark.parametrize('kind,lines,video', [
    ('home', [], True), ('control', [], True), ('other', ['Configurações', 'Troféus', 'Energia'], True),
    ('other', ['Quem está usando este controle?'], True), ('other', [], False)])
def test_presence_without_safe_video_cannot_release(rig, runtime_rig, monkeypatch, kind, lines, video):
    from consoleagent.runtime import Fail
    r = runtime_rig
    monkeypatch.setattr(r.vision, 'ps5_screen', lambda *a: kind)
    monkeypatch.setattr(r.vision, 'read_text', lambda *a: lines)
    r.frame.ok = video
    with pytest.raises(Fail):
        r.runtime._open_game(r.target, r.job, r.game)
    assert len(posts(rig)) == 1 and rig.clock.now >= 60


def test_profile_is_checked_after_cloud_open(runtime_rig, rig):
    r = runtime_rig
    calls = []
    def profile():
        calls.append(len(posts(rig)))
        return False
    from consoleagent.standard_flow import ps5_cloud_observation
    result = ps5_cloud_observation(SimpleNamespace(read=good), TITLE, 'Jogo fictício',
        lambda: r.frame.image, lambda: True, safe_screen=True, verify_profile=profile)
    assert result is None and calls == [0]


def test_duid_only_comes_from_local_config(runtime_rig):
    from consoleagent.runtime import target_from
    r = runtime_rig
    r.runtime.cfg.consoles = {'PS5-1': {'ps5_cloud_duid': DUID}}
    body = {'target': {'console_identifier': 'PS5-1', 'ps5_cloud_duid': 'untrusted'}}
    assert target_from(r.runtime.cfg, 'console', body).ps5_cloud_duid == DUID
    body['target']['console_identifier'] = 'unconfigured'
    assert target_from(r.runtime.cfg, 'console', body).ps5_cloud_duid == ''


@pytest.mark.parametrize('update', [
    {'ps5_cloud_launch_enabled': 'true'}, {'ps5_cloud_observation_seconds': 59},
    {'ps5_cloud_observation_seconds': True}, {'ps5_cloud_inconclusive_seconds': 0},
    {'ps5_cloud_inconclusive_seconds': float('inf')}, {'consoles': {'fake': {'ps5_cloud_duid': '../bad'}}}])
def test_invalid_config_is_rejected(tmp_path, update):
    from consoleagent.config import load, ConfigError
    path = tmp_path / 'cfg.json'
    path.write_text(json.dumps(dict(api_url='fake', agent_token='fake', api_to_agent_token='fake', **update)))
    with pytest.raises(ConfigError):
        load(path)


def test_crash_after_intent_remains_pending_on_restart(rig):
    original = rig.client._transport.handler
    def handler(request):
        if request.method == 'POST':
            raise KeyboardInterrupt()
        return original(request)
    rig.client._transport = httpx.MockTransport(handler)
    with pytest.raises(KeyboardInterrupt):
        run(rig)
    with pytest.raises(CloudLaunchError, match='pending'):
        rig.launcher().check_pending()


def test_diary_excludes_other_process(rig):
    import subprocess
    import sys
    launcher = rig.launcher()
    script = '''
import sys
from consoleagent.cloud_launch import CloudLauncher, CloudLaunchError
try:
    CloudLauncher(None, sys.argv[2], journal_dir=sys.argv[1]).check_pending()
    print('unexpected')
except CloudLaunchError as e:
    print(e.reason)
'''
    with launcher.journal.locked():
        result = subprocess.run([sys.executable, '-B', '-c', script, str(rig.root), DUID],
                                capture_output=True, text=True, timeout=10)
    assert result.returncode == 0 and result.stdout.strip() == 'pending'


def test_auth_failure_before_post_allows_fallback(rig):
    original = rig.client._transport.handler
    def handler(request):
        response = original(request)
        if request.url.path.endswith('/clients'):
            rig.app.update('record', expires_at=0)
        if request.url.path.endswith('/token'):
            return httpx.Response(400, json={'error': 'invalid_grant'})
        return response
    rig.client._transport = httpx.MockTransport(handler)
    assert run(rig) is None
    assert not [r for r in posts(rig) if r.url.path.endswith('/commands')]
    assert not list(rig.root.glob('*.json'))


def test_client_never_exposes_transport_exception_or_token(rig, caplog):
    original = rig.client._transport.handler
    def handler(request):
        if request.method == 'POST':
            raise httpx.ReadError('fake-access fake-refresh private-personal-data', request=request)
        return original(request)
    rig.client._transport = httpx.MockTransport(handler)
    with pytest.raises(CloudLaunchError) as error:
        run(rig)
    output = str(error.value) + caplog.text + ''.join(p.read_text() for p in rig.root.glob('*.json'))
    assert all(secret not in output for secret in ('fake-access', 'fake-refresh', 'private-personal-data'))


def test_runtime_reuses_ps5_detect_code_on_safe_fallback(rig, runtime_rig, monkeypatch):
    r = runtime_rig
    r.runtime.cfg.ps5_app_presence_enabled = True
    r.job.reservation_id = ''
    r.game.update(detect=True, force=True)
    rig.settings['inventory'] = []
    monkeypatch.setattr(r.runtime, 'ensure_pad', lambda: 'existing-pad')
    seen = []
    def detect(*args, **kwargs):
        seen.append(True)
        return r.flow.FlowResult(TITLE, 'Original', 'menu PS5', 1, 'original')
    monkeypatch.setattr(r.flow, '_ps5_detect_code', detect)
    r.runtime._open_game(r.target, r.job, r.game)
    assert seen == [True] and not posts(rig)


def test_runtime_accepts_normalized_title_code(rig, runtime_rig):
    r = runtime_rig
    r.game['title_id'] = 'ppsa12345_00'
    r.runtime._open_game(r.target, r.job, r.game)
    assert r.job.data['title_id'] == TITLE


def test_profile_rejection_uses_existing_proof_without_post(rig, runtime_rig, monkeypatch):
    from consoleagent.runtime import Fail
    r = runtime_rig
    r.runtime.cfg.screen_guard_enabled = True
    r.target.profile_version = 1
    r.target.expected_profile_name = 'Perfil autorizado'
    r.target.profile_name_unique = True
    r.game['title_id'] = TITLE
    seen = []
    def verify(*args):
        seen.append(bool(posts(rig)))
        return False
    monkeypatch.setattr(r.runtime, '_verify_menu_profile', verify)
    monkeypatch.setattr(r.runtime, 'ensure_pad', lambda: 'existing-pad')
    def legacy(*args, **kwargs):
        assert kwargs['safe_screen'] is True
        if not kwargs['verify_profile']():
            raise r.flow.PS5FlowError('Perfil não confirmado pelo fluxo existente.')
        pytest.fail('Perfil divergente não pode liberar preparo')
    monkeypatch.setattr(r.flow, 'open_game', legacy)
    with pytest.raises(Fail):
        r.runtime._open_game(r.target, r.job, r.game)
    assert seen == []  # A prova PS4 não deve ser consultada para cloud PS5.
    assert r.job.data['cloud_launch'] == 'profile_proof_unavailable'
    assert not rig.calls


def test_ocr_failure_never_releases_or_leaks_raw_message(rig, runtime_rig, monkeypatch):
    from consoleagent.runtime import Fail
    r = runtime_rig
    def broken(*args):
        raise RuntimeError('sensitive-screen-content')
    monkeypatch.setattr(r.vision, 'read_text', broken)
    with pytest.raises(Fail) as error:
        r.runtime._open_game(r.target, r.job, r.game)
    assert 'sensitive-screen-content' not in str(error.value)
    assert rig.clock.now >= 60


def test_recognition_requires_name_from_presence(rig, runtime_rig, monkeypatch):
    from consoleagent.runtime import Fail
    from consoleagent import presence_app
    r = runtime_rig
    r.job.reservation_id = ''
    r.game.update(detect=True, force=True)
    monkeypatch.setattr(presence_app, 'AppPresence', lambda *a: SimpleNamespace(
        read=lambda: Presence(True, TITLE)))
    with pytest.raises(Fail, match='tentativas automáticas estão suspensas'):
        r.runtime._open_game(r.target, r.job, r.game)
    assert r.job.data['cloud_launch'] == 'unconfirmed'
    assert len(posts(rig)) == 1


def test_status_429_stops_polling_and_has_no_fallback(rig):
    original = rig.client._transport.handler
    status_calls = []
    def handler(request):
        if request.method == 'GET' and request.url.path.endswith('/commands'):
            status_calls.append(True)
            return httpx.Response(429, headers={'Retry-After': '900'})
        return original(request)
    rig.client._transport = httpx.MockTransport(handler)
    with pytest.raises(CloudLaunchError, match='status_unavailable'):
        run(rig)
    assert len(status_calls) == 1 and len(posts(rig)) == 1
    assert rig.clock.now == 0
    assert rig.client._gate.blocked_until == 900


def test_cloud_defaults_are_opt_in():
    from consoleagent.config import AgentConfig
    cfg = AgentConfig('fake', 'fake', 'fake')
    assert cfg.ps5_cloud_launch_enabled is False
    assert cfg.ps5_cloud_observation_seconds >= 60
    assert cfg.ps5_cloud_inconclusive_seconds == 600


def test_previous_title_can_lag_twenty_three_seconds(rig):
    def observe():
        return Presence(True, 'PPSA99999') if rig.clock.now < 23 else good()
    assert run(rig, observe=observe).title_id == TITLE
    assert rig.clock.now == 26
    assert len(posts(rig)) == 1


def test_divergent_title_resets_confirmation_sequence(rig):
    readings = iter([good(), Presence(True, 'PPSA99999'), good(), good()])
    assert run(rig, observe=lambda: next(readings)).title_id == TITLE
    assert rig.clock.now == 6
    assert len(posts(rig)) == 1


def test_runtime_waits_for_previous_title_to_clear(rig, runtime_rig, monkeypatch):
    from consoleagent import presence_app
    r = runtime_rig
    def read():
        return Presence(True, 'PPSA99999') if rig.clock.now < 23 else good()
    monkeypatch.setattr(presence_app, 'AppPresence', lambda *a: SimpleNamespace(read=read))
    r.runtime._open_game(r.target, r.job, r.game)
    assert r.job.data['title_id'] == TITLE
    assert rig.clock.now == 26 and len(posts(rig)) == 1


def test_runtime_reports_wrong_title_only_at_deadline(rig, runtime_rig, monkeypatch):
    from consoleagent import presence_app
    from consoleagent.runtime import Fail
    r = runtime_rig
    monkeypatch.setattr(presence_app, 'AppPresence', lambda *a: SimpleNamespace(
        read=lambda: Presence(True, 'PPSA99999')))
    with pytest.raises(Fail, match='tentativas automáticas estão suspensas'):
        r.runtime._open_game(r.target, r.job, r.game)
    assert r.job.data['cloud_launch'] == 'wrong_title'
    assert rig.clock.now == 60 and len(posts(rig)) == 1


@pytest.mark.parametrize('observation', [None, Presence(True, 'PPSA99999')])
def test_confirmed_duplicate_failure_does_not_quarantine(rig, observation):
    run(rig)
    path = next(rig.root.glob('*.json'))
    confirmed = path.read_bytes()
    with pytest.raises(CloudLaunchError):
        run(rig, observe=lambda: observation, launcher=rig.launcher())
    assert path.read_bytes() == confirmed
    rig.launcher().check_pending()
    assert len(posts(rig)) == 1


@pytest.mark.parametrize('status', [401, 403, 429])
def test_status_refusal_fails_promptly_as_inconclusive(rig, status):
    original = rig.client._transport.handler
    status_calls = []
    def handler(request):
        if request.method == 'GET' and request.url.path.endswith('/commands'):
            status_calls.append(True)
            return httpx.Response(status)
        return original(request)
    rig.client._transport = httpx.MockTransport(handler)
    with pytest.raises(CloudLaunchError, match='status_unavailable'):
        run(rig, observe=lambda: pytest.fail('Status recusado não deve continuar observando'))
    assert rig.clock.now == 0 and len(status_calls) == 1 and len(posts(rig)) == 1
    row = json.loads(next(rig.root.glob('*.json')).read_text())
    assert row['state'] == 'inconclusive' and row['blocked_until'] == 600


@pytest.mark.parametrize('profile_confirmed', [False, True])
def test_screen_guard_uses_existing_flow_without_cloud(rig, runtime_rig, monkeypatch, profile_confirmed):
    from consoleagent.runtime import Fail
    r = runtime_rig
    r.runtime.cfg.screen_guard_enabled = True
    r.target.profile_version = 1
    r.target.expected_profile_name = 'Perfil autorizado'
    r.target.profile_name_unique = True
    seen = []
    monkeypatch.setattr(r.runtime, 'ensure_pad', lambda: 'existing-pad')
    monkeypatch.setattr(r.runtime, '_verify_menu_profile', lambda *a: profile_confirmed)
    def legacy(*args, **kwargs):
        seen.append(kwargs)
        assert kwargs['safe_screen'] is True
        if not kwargs['verify_profile']():
            raise r.flow.PS5FlowError('Perfil não confirmado pelo fluxo existente.')
        return r.flow.FlowResult(TITLE, 'Original', 'menu PS5', 1, 'original')
    monkeypatch.setattr(r.flow, 'open_game', legacy)
    with pytest.raises(Fail, match='profile_proof_unavailable'):
        r.runtime._open_game(r.target, r.job, r.game)
    assert seen == []  # Nenhuma navegação pode substituir a prova PS5 ausente.
    assert r.job.data['ps5_readiness']['profile_proof'] == 'unavailable'
    assert not rig.calls


@pytest.mark.parametrize('enabled', [False, True])
@pytest.mark.parametrize('source', ['panel', 'config'])
@pytest.mark.parametrize('panel_test', [False, True])
def test_ps5_without_code_preserves_registered_script(rig, runtime_rig, monkeypatch, enabled, source, panel_test):
    import consoleagent.runtime as runtime_module
    r = runtime_rig
    r.runtime.cfg.ps5_cloud_launch_enabled = enabled
    r.game.pop('title_id')
    if panel_test:
        r.job.reservation_id = ''
        r.game['force'] = True
    r.target.games['fake'] = ['circle']
    if source == 'panel':
        r.game['launch'] = {'steps': ['cross']}
    monkeypatch.setattr(r.runtime, 'ensure_pad', lambda: 'existing-pad')
    monkeypatch.setattr(r.runtime, '_standard_open', lambda *a: pytest.fail('Roteiro cadastrado não pode ser ignorado'))
    executed = []
    monkeypatch.setattr(runtime_module, 'run_pad_steps', lambda pad, steps, *a, **k: executed.append((pad, steps)))
    result = r.runtime._open_game(r.target, r.job, r.game)
    assert executed == [('existing-pad', ['cross'] if source == 'panel' else ['circle'])]
    assert ('roteiro do painel' if source == 'panel' else 'roteiro do agente') in result
    assert r.runtime.ready_game == 'fake'
    assert not rig.calls


@pytest.mark.parametrize('fallback', ['screen_guard', 'script'])
def test_pending_command_blocks_even_when_cloud_path_is_ineligible(rig, runtime_rig, monkeypatch, fallback):
    from consoleagent.runtime import Fail
    import consoleagent.runtime as runtime_module
    rig.settings['post'] = 'timeout'
    with pytest.raises(CloudLaunchError):
        run(rig)
    calls_before = len(rig.calls)
    r = runtime_rig
    if fallback == 'screen_guard':
        r.runtime.cfg.screen_guard_enabled = True
    else:
        r.game.pop('title_id')
        r.game['launch'] = {'steps': ['cross']}
    monkeypatch.setattr(r.runtime, '_standard_open', lambda *a: pytest.fail('Pendência impede navegação'))
    monkeypatch.setattr(runtime_module, 'run_pad_steps', lambda *a, **k: pytest.fail('Pendência impede roteiro'))
    with pytest.raises(Fail, match='tentativas automáticas estão suspensas'):
        r.runtime._open_game(r.target, r.job, r.game)
    assert r.job.data['cloud_launch'] == 'pending'
    assert len(rig.calls) == calls_before


def test_inconclusive_cloud_launch_returns_cloud_rule_without_ocr_or_identifiers(rig, runtime_rig, monkeypatch):
    from consoleagent.runtime import Fail
    r = runtime_rig
    monkeypatch.setattr(r.vision, 'read_text', lambda image: ['Texto secreto da tela', 'Algo deu errado com este jogo'])
    with pytest.raises(Fail, match='tentativas automáticas estão suspensas'):
        r.runtime._open_game(r.target, r.job, r.game)
    assert r.job.data['cloud_launch'] == 'unconfirmed'
    assert r.job.data['cloud_blocked_until'] > 0
    assert r.job.data['cloud_rule'] == {
        'reason': 'palavra_bloqueada',
        'rule': 'algo deu errado com este jogo',
    }
    serialized = json.dumps(r.job.data)
    assert 'Texto secreto' not in serialized
    assert DUID not in serialized


def test_inconclusive_cloud_launch_returns_cloud_rule_without_rule_for_home_screen(rig, runtime_rig, monkeypatch):
    from consoleagent.runtime import Fail
    r = runtime_rig
    monkeypatch.setattr(r.vision, 'ps5_screen', lambda *a: 'home')
    with pytest.raises(Fail, match='tentativas automáticas estão suspensas'):
        r.runtime._open_game(r.target, r.job, r.game)
    assert r.job.data['cloud_launch'] == 'unconfirmed'
    assert r.job.data['cloud_rule'] == {'reason': 'tela_home', 'rule': None}


def test_pending_journal_without_observation_does_not_set_cloud_rule(rig, runtime_rig):
    from consoleagent.runtime import Fail
    rig.settings['post'] = 'timeout'
    with pytest.raises(CloudLaunchError):
        run(rig)
    r = runtime_rig
    with pytest.raises(Fail, match='tentativas automáticas estão suspensas'):
        r.runtime._open_game(r.target, r.job, r.game)
    assert r.job.data['cloud_launch'] == 'pending'
    assert 'cloud_rule' not in r.job.data
