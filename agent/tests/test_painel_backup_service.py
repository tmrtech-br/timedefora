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
from installer.engine import Hooks, Installer, Settings, StageError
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
    s = Settings(backup=tmp_path / 'b.tdfbackup', root=tmp_path / 'root', password='SenhaLongaSegura123!')
    assert s.allow_elevation is True
    assert s.start_services is True
    assert s.check_api is True
    inst = Installer(s)
    names = [name for name, _ in inst.steps()]
    assert len(names) == 16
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


def test_engine_can_start_services_hook_blocks_even_when_confirmed(tmp_path):
    called = []
    s = Settings(
        backup=tmp_path / 'b.tdfbackup',
        root=tmp_path / 'root',
        password='SenhaLongaSegura123!',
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

    class FakeInstaller:
        def __init__(self, config, hooks=None):
            seen_settings.append((config, hooks))
            self.s = config
            self.hooks = hooks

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
    res = svc.restore(
        str(tmp_path / 'backup.tdfbackup'),
        str(tmp_path / 'root'),
        'SenhaUltraSecreta987!',
        'sistema',
        confirmed=True,
        confirm_start_services=True,
        confirm_check_api=True,
    )
    assert res['ok'] is True
    assert start_calls == []
    assert seen_settings[0][0].password == ''
    assert 'SenhaUltraSecreta987!' not in json.dumps(res)
    assert 'SenhaUltraSecreta987!' not in json.dumps(svc.status())
    assert 'SenhaUltraSecreta987!' not in json.dumps(svc.history())


def test_restore_starts_services_only_with_explicit_confirmation_and_idle_outside_tests(tmp_path):
    events = []
    session_state = {'status': 'idle'}

    class FakeInstaller:
        def __init__(self, config, hooks=None):
            self.s = config
            self.hooks = hooks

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
    r1 = svc.restore('C:/bak/a.tdfbackup', str(tmp_path), 'SenhaLongaSegura123!', 'sistema', confirmed=True)
    assert r1['ok'] and events == []

    # Com confirm_start_services + confirm_check_api + idle -> inicia
    r2 = svc.restore(
        'C:/bak/a.tdfbackup', str(tmp_path), 'SenhaLongaSegura123!', 'sistema',
        confirmed=True, confirm_start_services=True, confirm_check_api=True,
    )
    assert r2['ok'] and events == ['start', 'api']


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
