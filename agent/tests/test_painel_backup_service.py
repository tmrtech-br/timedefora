"""Testes do adaptador de backup/restauração do painel e ganchos do motor installer/ (card 452)."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from installer import pack
from installer.engine import Hooks, Installer, Settings, StageError, Runner
from painel.backup_service import BackupService


def test_validacao_reutiliza_motor_e_nao_revela_erro():
    events = []

    def settings(**kwargs):
        return SimpleNamespace(**kwargs, missing=[])

    class FakeInstaller:
        def __init__(self, config):
            self.config = config

        def preflight(self):
            events.append('preflight')
            raise ValueError(self.config.password)

        def save(self):
            events.append('save')

    service = BackupService(FakeInstaller, settings)
    result = service.execute('save', 'x', 'y', 'senha-exemplo', 'sistema')
    assert not result['ok']
    assert 'senha-exemplo' not in str(result)
    assert events == ['preflight']


def test_backup_parcial_e_operacao_concorrente():
    def settings(**kwargs):
        return SimpleNamespace(**kwargs, missing=[])

    class FakeInstaller:
        def __init__(self, config):
            self.config = config

        def preflight(self):
            pass

        def save(self):
            self.config.missing.append('arquivo ausente')

    service = BackupService(FakeInstaller, settings)
    assert service.execute('save', 'x', 'y', 'senha-exemplo', 'sistema')['parcial']
    service._lock.acquire()
    try:
        assert not service.execute('verify', 'x', 'y', 'senha-exemplo', 'sistema')['ok']
    finally:
        service._lock.release()


def test_exe_standalone_steps_unchanged_by_default(tmp_path):
    """O executável independente continua com exatamente as mesmas etapas padrão."""
    s = Settings(
        backup=tmp_path / 'b.tdfbackup',
        root=tmp_path / 'root',
        password='SenhaLongaSegura123!',
        user=tmp_path / 'user',
        local=tmp_path / 'local',
        roaming=tmp_path / 'roaming',
    )
    assert s.allow_elevation is True
    assert s.start_services is True
    assert s.check_api is True
    inst = Installer(s)
    names = [name for name, _ in inst.steps()]
    assert len(names) == 17
    assert 'Iniciar sistema' in names
    assert 'Aguardar API responder' in names


def test_engine_hooks_block_elevation_service_start_and_api_probe(tmp_path, monkeypatch):
    called = []
    s = Settings(
        backup=tmp_path / 'b.tdfbackup',
        root=tmp_path / 'root',
        password='SenhaLongaSegura123!',
        user=tmp_path / 'user',
        local=tmp_path / 'local',
        roaming=tmp_path / 'roaming',
        allow_elevation=False,
        start_services=False,
        check_api=False,
    )
    hooks = Hooks(
        ps=lambda *a: called.append(('ps', a)),
        command=lambda *a, **k: called.append(('command', a)),
        start_services=lambda *a: called.append(('start', a)),
        check_health=lambda: called.append(('health',)),
        probe_service=lambda url: called.append(('probe', url)) or False,
        elevate_firewall=lambda py: called.append(('elevate', py)),
    )
    inst = Installer(s, hooks=hooks)
    names = [name for name, _ in inst.steps()]
    assert 'Iniciar sistema' not in names
    assert 'Aguardar API responder' not in names

    # Mesmo chamando diretamente, start/health/firewall/check_system respeitam as travas
    monkeypatch.setattr('installer.system.base_python', lambda _: 'C:/Python311/python.exe')
    monkeypatch.setattr('installer.system.firewall_present', lambda: False)
    monkeypatch.setattr('installer.system.task_names', lambda: [])
    s.tdf.mkdir(parents=True, exist_ok=True)

    inst.firewall()
    inst.start()
    inst.health()
    inst.check_system()

    assert called == []
    assert any('não eleva permissões' in w for w in s.warnings)


def test_restauracao_painel_ignora_registro_e_prossegue(tmp_path, monkeypatch):
    s = Settings(tmp_path / 'backup', tmp_path / 'root', 'senha-de-backup-teste',
                 user=tmp_path / 'user', local=tmp_path / 'local', roaming=tmp_path / 'roaming',
                 allow_elevation=False, start_services=False, check_api=False)
    install = Installer(s)
    called = []
    monkeypatch.setattr('installer.engine.subprocess.run', lambda *a, **kw: pytest.fail('Não registrar tarefa real'))
    runner = Runner([('Conferir credencial', install.require_startup_credential),
                     ('Tarefa', install.startup), ('Concluir', lambda: called.append('concluiu'))])
    assert runner.run(lambda *args: None)
    assert called == ['concluiu']
    assert any('início automático' in warning.lower() for warning in s.warnings)


def test_engine_can_start_services_hook_blocks_even_when_confirmed(tmp_path):
    called = []
    s = Settings(
        backup=tmp_path / 'b.tdfbackup',
        root=tmp_path / 'root',
        password='SenhaLongaSegura123!',
        user=tmp_path / 'user',
        local=tmp_path / 'local',
        roaming=tmp_path / 'roaming',
        start_services=True,
        check_api=True,
    )
    hooks = Hooks(
        start_services=lambda *a: called.append('start'),
        check_health=lambda: called.append('health'),
        probe_service=lambda url: called.append(('probe', url)) or False,
        can_start_services=lambda: (False, 'Sessão de jogo ativa detectada.'),
    )
    inst = Installer(s, hooks=hooks)
    inst.start()
    inst.health()
    assert called == []
    assert any('Sessão de jogo ativa' in w for w in s.warnings)


def test_restore_requires_explicit_confirmation_and_idle_session(tmp_path):
    instantiated = []

    class FakeInstaller:
        def __init__(self, config, hooks=None):
            instantiated.append(config)

    # Sem confirmação explícita -> recusa
    svc = BackupService(
        FakeInstaller,
        lambda **kw: SimpleNamespace(**kw, warnings=[], preserved_newer=[], missing=[], report=''),
        session_checker=lambda: {'status': 'idle', 'reasons': []},
        history_dir=tmp_path / 'hist',
    )
    r_no_confirm = svc.restore('C:/bak/a.tdfbackup', str(tmp_path), 'SenhaLongaSegura123!', 'sistema', confirmed=False)
    assert not r_no_confirm['ok'] and 'confirme explicitamente' in r_no_confirm['mensagem'].lower()
    assert instantiated == []

    # Com sessão ativa ou desconhecida -> recusa fail-closed
    for st in ('active', 'unknown'):
        svc_blocked = BackupService(
            FakeInstaller,
            lambda **kw: SimpleNamespace(**kw, warnings=[], preserved_newer=[], missing=[], report=''),
            session_checker=lambda st=st: {'status': st, 'reasons': ['sinal']},
            history_dir=tmp_path / 'hist',
        )
        r = svc_blocked.restore('C:/bak/a.tdfbackup', str(tmp_path), 'SenhaLongaSegura123!', 'sistema', confirmed=True)
        assert not r['ok'] and r.get('bloqueado') is True
        assert instantiated == []


def test_restore_never_starts_services_in_test_mode_and_clears_password(tmp_path):
    seen_settings = []
    start_calls = []
    bak_file = tmp_path / 'backup.tdfbackup'
    bak_file.write_bytes(b'fake-pack')

    class FakeInstaller:
        def __init__(self, config, hooks=None):
            seen_settings.append((config, hooks))
            self.s = config
            self.hooks = hooks
            self.header = {'mode': config.scope, 'created': '2026-12-20T12:00:00-03:00', 'partial': False}
            self.packed = False
            self.newer_files = []
            self.newer_secrets = []

        def preflight(self):
            return None

        def steps(self):
            def _step():
                assert self.s.allow_elevation is False
                assert self.s.start_services is False
                assert self.s.check_api is False
                ok, _ = self.hooks.can_start_services()
                assert ok is False
                if ok:
                    start_calls.append('started')
            return [('Simular restauração', _step)]

    svc = BackupService(
        FakeInstaller,
        lambda **kw: SimpleNamespace(**kw, warnings=[], preserved_newer=[], missing=[], report='ok'),
        session_checker=lambda: {'status': 'idle', 'reasons': []},
        history_dir=tmp_path / 'hist',
        in_test_mode=True,
    )
    pv = svc.preview_restore(str(bak_file), str(tmp_path / 'root'), 'SenhaUltraSecreta987!', 'sistema')
    assert pv['ok'] is True and pv['plano_id']
    res = svc.restore(
        str(bak_file),
        str(tmp_path / 'root'),
        'SenhaUltraSecreta987!',
        'sistema',
        confirmed=True,
        plan_id=pv['plano_id'],
        confirm_start_services=True,
        confirm_check_api=True,
    )
    assert res['ok'] is True
    assert start_calls == []
    assert seen_settings[-1][0].password == ''
    assert 'SenhaUltraSecreta987!' not in json.dumps(res)
    assert 'SenhaUltraSecreta987!' not in json.dumps(svc.status())
    assert 'SenhaUltraSecreta987!' not in json.dumps(svc.history())


def test_restore_starts_services_only_with_explicit_confirmation_and_idle_outside_tests(tmp_path):
    events = []
    session_state = {'status': 'idle'}
    bak_file = tmp_path / 'a.tdfbackup'
    bak_file.write_bytes(b'fake-pack')

    class FakeInstaller:
        def __init__(self, config, hooks=None):
            self.s = config
            self.hooks = hooks
            self.header = {'mode': config.scope, 'created': '2026-12-20T12:00:00-03:00', 'partial': False}
            self.packed = False
            self.newer_files = []
            self.newer_secrets = []

        def preflight(self):
            return None

        def steps(self):
            def _start():
                if self.s.start_services and self.hooks.can_start_services()[0]:
                    events.append('start')
                if self.s.check_api and self.hooks.can_start_services()[0]:
                    events.append('api')
            return [('Etapa final', _start)]

    svc = BackupService(
        FakeInstaller,
        lambda **kw: SimpleNamespace(**kw, warnings=[], preserved_newer=[], missing=[], report=''),
        session_checker=lambda: {'status': session_state['status'], 'reasons': []},
        history_dir=tmp_path / 'hist',
        in_test_mode=False,
    )

    # Sem confirm_start_services -> não inicia
    pv1 = svc.preview_restore(str(bak_file), str(tmp_path), 'SenhaLongaSegura123!', 'sistema')
    r1 = svc.restore(str(bak_file), str(tmp_path), 'SenhaLongaSegura123!', 'sistema', confirmed=True, plan_id=pv1['plano_id'])
    assert r1['ok'] and events == []

    # Com confirm_start_services + confirm_check_api + idle -> inicia
    pv2 = svc.preview_restore(str(bak_file), str(tmp_path), 'SenhaLongaSegura123!', 'sistema')
    r2 = svc.restore(
        str(bak_file), str(tmp_path), 'SenhaLongaSegura123!', 'sistema',
        confirmed=True, plan_id=pv2['plano_id'], confirm_start_services=True, confirm_check_api=True,
    )
    assert r2['ok'] and events == ['start', 'api']


def test_a3_restore_binds_confirmation_to_single_use_non_expired_plan_id(tmp_path):
    """A3: restaurar exige plano_id válido do conferir, para os mesmos alvo/arquivo, não expirado e de uso único."""
    bak1 = tmp_path / 'bak1.tdfbackup'
    bak2 = tmp_path / 'bak2.tdfbackup'
    bak1.write_bytes(b'conteudo-1')
    bak2.write_bytes(b'conteudo-2')
    now = {'t': 100.0}

    class FakeInstaller:
        def __init__(self, config, hooks=None):
            self.s = config
            self.header = {'mode': config.scope, 'created': '2026-12-20T12:00:00-03:00', 'partial': False}
            self.packed = False
            self.newer_files = []
            self.newer_secrets = []

        def preflight(self):
            return None

        def steps(self):
            return [('Restaurar', lambda: None)]

    svc = BackupService(
        FakeInstaller,
        lambda **kw: SimpleNamespace(**kw, warnings=[], preserved_newer=[], missing=[], report=''),
        session_checker=lambda: {'status': 'idle', 'reasons': []},
        history_dir=tmp_path / 'hist',
        plan_ttl_s=60.0,
        clock=lambda: now['t'],
    )

    # 1) Sem plano_id -> recusa
    r_no_plan = svc.restore(str(bak1), str(tmp_path / 'r1'), 'SenhaLongaSegura123!', 'sistema', confirmed=True)
    assert not r_no_plan['ok'] and 'plano' in r_no_plan['mensagem'].lower()

    # 2) Plano conferido para bak1/r1/sistema não serve para outro arquivo, outra raiz ou outro modo
    pv = svc.preview_restore(str(bak1), str(tmp_path / 'r1'), 'SenhaLongaSegura123!', 'sistema')
    assert pv['ok'] and pv['plano_id']
    pid = pv['plano_id']
    assert not svc.restore(str(bak2), str(tmp_path / 'r1'), 'SenhaLongaSegura123!', 'sistema', confirmed=True, plan_id=pid)['ok']
    assert not svc.restore(str(bak1), str(tmp_path / 'r2'), 'SenhaLongaSegura123!', 'sistema', confirmed=True, plan_id=pid)['ok']
    assert not svc.restore(str(bak1), str(tmp_path / 'r1'), 'SenhaLongaSegura123!', 'full', confirmed=True, plan_id=pid)['ok']

    # 3) Se o arquivo mudar em disco após o conferir, o plano é recusado
    bak1.write_bytes(b'conteudo-adulterado-maior')
    assert not svc.restore(str(bak1), str(tmp_path / 'r1'), 'SenhaLongaSegura123!', 'sistema', confirmed=True, plan_id=pid)['ok']

    # 4) Plano expirado é recusado
    pv_exp = svc.preview_restore(str(bak1), str(tmp_path / 'r1'), 'SenhaLongaSegura123!', 'sistema')
    now['t'] += 61.0
    r_exp = svc.restore(str(bak1), str(tmp_path / 'r1'), 'SenhaLongaSegura123!', 'sistema', confirmed=True, plan_id=pv_exp['plano_id'])
    assert not r_exp['ok'] and 'expirou' in r_exp['mensagem'].lower()

    # 5) Plano válido funciona uma vez e falha ao ser reutilizado
    pv_ok = svc.preview_restore(str(bak1), str(tmp_path / 'r1'), 'SenhaLongaSegura123!', 'sistema')
    r_ok = svc.restore(str(bak1), str(tmp_path / 'r1'), 'SenhaLongaSegura123!', 'sistema', confirmed=True, plan_id=pv_ok['plano_id'])
    assert r_ok['ok'] is True
    r_reuse = svc.restore(str(bak1), str(tmp_path / 'r1'), 'SenhaLongaSegura123!', 'sistema', confirmed=True, plan_id=pv_ok['plano_id'])
    assert not r_reuse['ok']


def test_a4_backup_service_default_guard_does_not_instantiate_supervisor_or_corrupt_state(tmp_path, monkeypatch):
    """A4: BackupService sem session_checker não instancia TestSupervisor nem altera state.json."""
    from painel import test_supervisor

    state_dir = tmp_path / 'sup-state'
    state_dir.mkdir()
    state_file = state_dir / 'state.json'
    original = json.dumps({'estado': 'rodando', 'run_id': 'run-em-curso'})
    state_file.write_text(original, encoding='utf-8')

    def _forbid_supervisor(*args, **kwargs):
        raise AssertionError('BackupService não deve instanciar TestSupervisor')

    monkeypatch.setattr(test_supervisor.TestSupervisor, '__init__', _forbid_supervisor)
    monkeypatch.setattr(test_supervisor, 'check_trusted_game_session', lambda: test_supervisor.GuardResult('idle'))

    bak = tmp_path / 'bak.tdfbackup'
    bak.write_bytes(b'ok')

    class FakeInstaller:
        def __init__(self, config, hooks=None):
            self.s = config
            self.header = {'mode': 'sistema', 'created': '2026-12-20T12:00:00-03:00', 'partial': False}
            self.packed = False
            self.newer_files = []
            self.newer_secrets = []

        def preflight(self):
            return None

        def steps(self):
            return [('Restaurar', lambda: None)]

    svc = BackupService(
        FakeInstaller,
        lambda **kw: SimpleNamespace(**kw, warnings=[], preserved_newer=[], missing=[], report=''),
        history_dir=tmp_path / 'hist',
    )
    pv = svc.preview_restore(str(bak), str(tmp_path / 'r'), 'SenhaLongaSegura123!', 'sistema')
    res = svc.restore(str(bak), str(tmp_path / 'r'), 'SenhaLongaSegura123!', 'sistema', confirmed=True, plan_id=pv['plano_id'])
    assert res['ok'] is True
    assert state_file.read_text(encoding='utf-8') == original


def _create_test_pack(pack_path: Path, password: str, scope: str = 'sistema') -> None:
    header = {
        'mode': scope,
        'created': '2026-12-20T12:00:00-03:00',
        'files': 4,
        'bytes': 100,
        'partial': False,
        'missing': [],
    }
    meta = {'user': 'C:/Users/old', 'root': 'D:/OldRoot', 'env': {}, 'tasks': [], 'missing': []}
    dpapi_items = {
        name: {'format': 'hex', 'data': 'c2Vn', 'mtime': 1700000000.0}
        for name in ('db-password.dpapi', 'api-app-secret.dpapi', 'deletion-hmac-key.dpapi', 'tunnel-token.dpapi')
    }
    secrets = {'dpapi': dpapi_items, 'psn': {}}
    with pack.PackWriter(pack_path, password, header) as w:
        w.add_bytes('_meta/meta.json', json.dumps(meta).encode('utf-8'))
        w.add_bytes('_meta/segredos.json', json.dumps(secrets).encode('utf-8'))
        w.add_bytes('tdf/Iniciar-Tudo.ps1', b'# ok')
        w.add_bytes('tdf/Iniciar-Api.ps1', b'# ok')
        w.add_bytes('tdf/Api-Supervisor.ps1', b'# ok')
        w.add_bytes('agent/config.json', b'{}')


@pytest.mark.skipif(os.name != 'nt', reason='installer.engine.preflight exige Windows')
def test_real_engine_verify_preview_and_full_orca_block_in_disposable_dir(tmp_path):
    bak_dir = tmp_path / 'backups'
    bak_dir.mkdir()
    pack_path = bak_dir / 'TimeDeFora-sistema-test.tdfbackup'
    pwd = 'SenhaDeTesteSuperSegura123!'
    _create_test_pack(pack_path, pwd, scope='sistema')

    root = tmp_path / 'root'
    root.mkdir()
    user = tmp_path / 'user'
    local = tmp_path / 'local'
    roaming = tmp_path / 'roaming'
    for d in (user, local, roaming):
        d.mkdir()

    def settings_factory(**kwargs):
        kwargs['user'] = user
        kwargs['local'] = local
        kwargs['roaming'] = roaming
        return Settings(**kwargs)

    orca_open = {'open': False}

    def fake_no_orca():
        if orca_open['open']:
            raise StageError('O Orca está aberto. Feche o Orca completamente antes de criar ou restaurar um backup Full.')

    svc = BackupService(
        Installer,
        settings_factory,
        history_dir=tmp_path / 'hist',
        session_checker=lambda: {'status': 'idle', 'reasons': []},
        installer_hooks=Hooks(no_orca=fake_no_orca),
    )

    # 1) Verify real sem alterar arquivos
    v = svc.verify(str(pack_path), str(root), pwd, 'sistema')
    assert v['ok'] is True
    assert not (local / 'Timedefora' / 'Iniciar-Tudo.ps1').exists()

    # 2) Preview real retorna contagem sem gravar nada
    pv = svc.preview_restore(str(pack_path), str(root), pwd, 'sistema')
    assert pv['ok'] is True
    assert pv['contagem']['novos'] >= 4
    assert not (local / 'Timedefora' / 'Iniciar-Tudo.ps1').exists()

    # 3) Senha errada falha sem vazar senha
    bad = svc.verify(str(pack_path), str(root), 'SenhaErradaCompletamente!', 'sistema')
    assert bad['ok'] is False
    assert 'SenhaErradaCompletamente!' not in json.dumps(bad)

    # 4) Full com Orca aberto falha sem encerrar Orca
    orca_open['open'] = True
    full_blocked = svc.verify(str(pack_path), str(root), pwd, 'full')
    assert full_blocked['ok'] is False
    assert 'Orca' in full_blocked['mensagem']

    # 5) Histórico registra operações sem senha
    hist = svc.history()
    assert hist['ok'] is True and len(hist['itens']) >= 3
    assert pwd not in json.dumps(hist)


def test_card464_folder_resolves_newest_tdfbackup_and_preserves_restore_guards(tmp_path):
    bak_dir = tmp_path / 'meus-backups'
    bak_dir.mkdir()
    older = bak_dir / 'TimeDeFora-sistema-20261219-100000.tdfbackup'
    newer = bak_dir / 'TimeDeFora-sistema-20261220-100000.tdfbackup'
    partial_tmp = bak_dir / 'TimeDeFora-sistema-20261220-120000.tdfbackup.partial'
    other = bak_dir / 'leia-me.txt'

    older.write_bytes(b'old-pack')
    newer.write_bytes(b'new-pack')
    partial_tmp.write_bytes(b'in-progress')
    other.write_text('ignorar', encoding='utf-8')
    os.utime(older, (1700000100, 1700000100))
    os.utime(newer, (1700000200, 1700000200))
    os.utime(partial_tmp, (1700000300, 1700000300))

    seen_backups: list[Path] = []
    session_state = {'status': 'idle'}
    pwd = 'SenhaPastaBackupSuperSegura123!'

    class FakeInstaller:
        def __init__(self, config, hooks=None):
            seen_backups.append(config.backup)
            self.s = config
            self.header = {'mode': config.scope, 'created': '2026-12-20T10:00:00-03:00', 'files': 5, 'partial': False}
            self.packed = False
            self.newer_files = []
            self.newer_secrets = []

        def preflight(self):
            return None

        def steps(self):
            return [('Restaurar', lambda: None)]

    svc = BackupService(
        FakeInstaller,
        lambda **kw: SimpleNamespace(**kw, missing=[], warnings=[], preserved_newer=[], report=''),
        session_checker=lambda: {'status': session_state['status'], 'reasons': ['sessao'] if session_state['status'] != 'idle' else []},
        history_dir=tmp_path / 'hist',
        in_test_mode=True,
    )

    # 1) Verificar passando pasta escolhe o .tdfbackup mais novo (ignora .partial e .txt)
    v = svc.verify(str(bak_dir), str(tmp_path / 'root'), pwd, 'sistema')
    assert v['ok'] is True
    assert v['resolvido_de_pasta'] is True
    assert Path(v['arquivo']) == newer
    assert seen_backups[-1] == newer
    assert pwd not in json.dumps(v)

    # 2) Conferir passando pasta vincula plano ao .tdfbackup mais novo
    pv = svc.preview_restore(str(bak_dir), str(tmp_path / 'root'), pwd, 'sistema')
    assert pv['ok'] is True and pv['plano_id']
    assert pv['resolvido_de_pasta'] is True
    assert Path(pv['arquivo']) == newer

    # 3) Restaurar passando pasta continua exigindo confirmacao e sessao parada
    r_unconf = svc.restore(str(bak_dir), str(tmp_path / 'root'), pwd, 'sistema', confirmed=False, plan_id=pv['plano_id'])
    assert r_unconf['ok'] is False

    session_state['status'] = 'active'
    r_active = svc.restore(str(bak_dir), str(tmp_path / 'root'), pwd, 'sistema', confirmed=True, plan_id=pv['plano_id'])
    assert r_active['ok'] is False and r_active.get('bloqueado') is True

    # 4) Com sessao parada e confirmacao, restaura usando o mesmo .tdfbackup mais novo
    session_state['status'] = 'idle'
    r_ok = svc.restore(str(bak_dir), str(tmp_path / 'root'), pwd, 'sistema', confirmed=True, plan_id=pv['plano_id'])
    assert r_ok['ok'] is True
    assert r_ok['resolvido_de_pasta'] is True
    assert Path(r_ok['arquivo']) == newer
    assert seen_backups[-1] == newer
    assert pwd not in json.dumps(r_ok)
    assert pwd not in json.dumps(svc.history())

    # 5) Se surgir um .tdfbackup mais novo na pasta apos conferir, o plano antigo e recusado
    pv2 = svc.preview_restore(str(bak_dir), str(tmp_path / 'root'), pwd, 'sistema')
    assert pv2['ok'] is True
    newest = bak_dir / 'TimeDeFora-sistema-20261220-150000.tdfbackup'
    newest.write_bytes(b'newest-pack')
    os.utime(newest, (1700000400, 1700000400))
    r_changed = svc.restore(str(bak_dir), str(tmp_path / 'root'), pwd, 'sistema', confirmed=True, plan_id=pv2['plano_id'])
    assert r_changed['ok'] is False and 'mudaram' in r_changed['mensagem'].lower()

    # 6) Pasta vazia sem .tdfbackup retorna erro claro
    empty_dir = tmp_path / 'pasta-vazia'
    empty_dir.mkdir()
    r_empty = svc.verify(str(empty_dir), str(tmp_path / 'root'), pwd, 'sistema')
    assert r_empty['ok'] is False and '.tdfbackup' in r_empty['mensagem']

    # 7) Pasta legada com MANIFESTO.sha256 continua aceita sem tentar buscar .tdfbackup
    legacy_dir = tmp_path / 'pasta-legada'
    legacy_dir.mkdir()
    (legacy_dir / 'MANIFESTO.sha256').write_text('', encoding='utf-8')
    r_legacy = svc.verify(str(legacy_dir), str(tmp_path / 'root'), pwd, 'sistema')
    assert r_legacy['ok'] is True and r_legacy['resolvido_de_pasta'] is False
    assert Path(r_legacy['arquivo']) == legacy_dir


def test_card464_partial_warnings_list_missing_part_names_without_leaking_password(tmp_path):
    pwd = 'SenhaSecretaParcial999!'
    bak_file = tmp_path / 'parcial.tdfbackup'
    bak_file.write_bytes(b'pack')

    class FakePartialInstaller:
        def __init__(self, config, hooks=None):
            self.s = config
            self.header = {
                'mode': config.scope,
                'created': '2026-12-20T12:00:00-03:00',
                'files': 12,
                'partial': True,
                'missing': [
                    'Chaves SSH: nada encontrado',
                    'Avatares e mídia: nada encontrado',
                    f'Item com senha {pwd}',
                ],
            }
            self.packed = False
            self.newer_files = []
            self.newer_secrets = []

        def preflight(self):
            return None

        def save(self):
            self.s.missing.extend([
                'Chaves SSH: nada encontrado',
                'Logins PSN: nada encontrado',
                f'Segredo vazado {pwd}',
            ])
            self.s.warnings.append('Backup PARCIAL: 3 parte(s) ficaram fora.')
            self.s.warnings.append('O banco de dados (Supabase, na nuvem) não entra neste backup.')
            self.s.result = bak_file

    svc = BackupService(
        FakePartialInstaller,
        lambda **kw: SimpleNamespace(**kw, missing=[], warnings=[], preserved_newer=[], report='', result=None),
        history_dir=tmp_path / 'hist',
        session_checker=lambda: {'status': 'idle', 'reasons': []},
        in_test_mode=True,
    )

    # 1) save(): aviso parcial lista os nomes das partes que ficaram fora e não vaza senha
    saved = svc.save(str(tmp_path), str(tmp_path / 'root'), pwd, 'sistema')
    assert saved['ok'] is True and saved['parcial'] is True
    assert saved['arquivo'] == str(bak_file)
    assert 'Chaves SSH: nada encontrado' in saved['faltantes']
    assert 'Logins PSN: nada encontrado' in saved['faltantes']
    assert 'Chaves SSH: nada encontrado' in saved['mensagem']
    assert 'Logins PSN: nada encontrado' in saved['mensagem']
    assert any('Chaves SSH: nada encontrado' in w and 'Logins PSN: nada encontrado' in w for w in saved['avisos'])
    assert not any(w.startswith('Backup PARCIAL:') for w in saved['avisos'])
    assert pwd not in json.dumps(saved)
    assert pwd not in json.dumps(svc.status())

    # 2) verify(): aviso parcial lista as partes ausentes do cabeçalho sem vazar senha
    verified = svc.verify(str(bak_file), str(tmp_path / 'root'), pwd, 'sistema')
    assert verified['ok'] is True and verified['parcial'] is True
    assert 'Chaves SSH: nada encontrado' in verified['faltantes']
    assert 'Avatares e mídia: nada encontrado' in verified['faltantes']
    assert 'Chaves SSH: nada encontrado' in verified['mensagem']
    assert any('Avatares e mídia: nada encontrado' in w for w in verified['avisos'])
    assert pwd not in json.dumps(verified)

    # 3) preview_restore(): inclui faltantes e aviso parcial nomeado
    pv = svc.preview_restore(str(bak_file), str(tmp_path / 'root'), pwd, 'sistema')
    assert pv['ok'] is True and pv['parcial'] is True
    assert 'Chaves SSH: nada encontrado' in pv['faltantes']
    assert any('Chaves SSH: nada encontrado' in w for w in pv['avisos'])
    assert pwd not in json.dumps(pv)
