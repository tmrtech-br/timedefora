"""Testes do backup e restauracao do ambiente de teste local (TimedeforaTest).

Somente pastas temporarias, dados falsos e comandos mockados (nunca toca o PC real).
"""
import json
import os
from unittest.mock import Mock

import pytest

from installer import engine, pack, system
from installer.engine import Installer
from test_backup_modes import PASSWORD, isolated, machine, names, put, restore, source  # noqa: F401

pytestmark = pytest.mark.skipif(os.name != 'nt', reason='DPAPI e caminhos do Windows')


def add_test_env(s):
    """Popula TimedeforaTest com arquivos esperados e artefatos pesados que devem ser excluidos."""
    put(s.test_env / 'config.json', json.dumps({
        'ci_python_version': '3.12',
        'preferred_pg_port': 55495,
        'pg_bin': str(s.test_env / 'pgsql/bin'),
        'default_repo_hint': str(s.root / '_worktrees/demo'),
    }, indent=2))
    put(s.test_env / 'deps-manifest.json', json.dumps({
        'python': {'ci_target': '3.12'},
        'postgresql': {'ci_target_major': '16'},
    }, indent=2))
    put(s.test_env / 'freeze-test.txt', 'pycryptodomex==3.23.0\npytest==8.3.4\n')
    put(s.test_env / 'scripts/Rodar-CI-Local.ps1', f"# Worktree: {s.root}\\locaplay\n")
    # Artefatos que NAO podem entrar no backup (banco descartavel, venvs, node_modules, binarios, logs, segredos)
    put(s.test_env / 'venv/Scripts/python.exe', b'PY')
    put(s.test_env / '.venv/Scripts/python.exe', b'PY')
    put(s.test_env / 'pgsql/bin/postgres.exe', b'PG')
    put(s.test_env / 'pgdata/PG_VERSION', '16')
    put(s.test_env / 'pgdata-dev/PG_VERSION', '16')
    put(s.test_env / 'runs/run-1/pgdata/base/1', b'DATA')
    put(s.test_env / 'node_modules/pkg/index.js', 'module.exports = 1')
    put(s.test_env / 'logs/ci-local.log', 'log')
    put(s.test_env / 'segredo.dpapi', 'nunca-incluir')
    put(s.test_env / '_download/pg.zip', b'ZIP')


@pytest.mark.parametrize('scope', ['sistema', 'full'])
def test_backup_includes_test_env_config_scripts_deps_and_excludes_disposable_and_venvs(tmp_path, scope):
    s = source(tmp_path, scope)
    add_test_env(s)
    installer = Installer(s)
    installer.save()

    found = names(s.result)
    assert {
        'tdf-test/config.json',
        'tdf-test/deps-manifest.json',
        'tdf-test/freeze-test.txt',
        'tdf-test/scripts/Rodar-CI-Local.ps1',
    } <= found

    test_entries = [n for n in found if n.startswith('tdf-test/')]
    for forbidden in ('venv/', '.venv/', 'pgsql/', 'pgdata', 'runs/', 'node_modules/', 'logs/', '.dpapi', '_download/'):
        assert not any(forbidden in n for n in test_entries), f'Nao deveria incluir {forbidden}: {test_entries}'

    _, _, meta = pack.verify(s.result, PASSWORD)
    assert 'freeze-test.txt' in meta


def test_missing_test_env_does_not_mark_backup_partial(tmp_path):
    s = source(tmp_path, 'sistema')
    put(s.user / '.config/ferramenta.json', '{}')
    put(s.tdf / 'api-venv/Scripts/python.exe')
    (s.repo / '.git').mkdir(parents=True)
    assert not s.test_env.exists()

    installer = Installer(s)
    installer.save()
    assert not any('teste local' in m.lower() for m in s.missing)


def test_restore_remaps_test_env_paths_and_reports_in_check_system(tmp_path, monkeypatch):
    s = source(tmp_path, 'sistema')
    add_test_env(s)
    Installer(s).save()

    target = machine(tmp_path, 'pc-novo', 'restore', 'sistema', confirmed=True)
    target.backup = s.result
    restorer = Installer(target)
    restore(restorer)

    cfg_path = target.test_env / 'config.json'
    script_path = target.test_env / 'scripts/Rodar-CI-Local.ps1'
    assert cfg_path.is_file()
    assert (target.test_env / 'deps-manifest.json').is_file()
    assert (target.test_env / 'freeze-test.txt').is_file()
    assert script_path.is_file()
    assert not (target.test_env / 'venv').exists()
    assert not (target.test_env / 'runs').exists()
    assert not (target.test_env / 'pgdata').exists()

    cfg = json.loads(cfg_path.read_text(encoding='utf-8'))
    assert str(target.user) in cfg['pg_bin']
    assert str(target.root) in cfg['default_repo_hint']
    assert str(target.root) in script_path.read_text(encoding='utf-8-sig')

    monkeypatch.setattr(system, 'responds', Mock(return_value=True))
    monkeypatch.setattr(system, 'firewall_present', Mock(return_value=True))
    restorer.check_system()
    assert '[OK] Ambiente de teste local (config e dependências)' in target.report
    assert 'ci-local.ps1 -SetupOnly' in target.report


def test_restore_ignores_existing_portable_pgsql_with_non_strict_json(tmp_path):
    """Regressao PR #583: pgsql/pgAdmin 4 ja existente com tsconfig.json (comentarios) nao pode quebrar paths()."""
    s = source(tmp_path, 'sistema')
    add_test_env(s)
    Installer(s).save()

    target = machine(tmp_path, 'pc-existente', 'restore', 'sistema', confirmed=True)
    target.backup = s.result
    # Simula PostgreSQL portatil ja presente em TimedeforaTest com JSON com comentarios (como pgAdmin 4/tsconfig.json)
    tsconfig = put(
        target.test_env / 'pgsql/pgAdmin 4/web/tsconfig.json',
        '{\n  // comentario estilo JSONC presente no pgAdmin 4\n  "compilerOptions": {}\n}\n',
    )
    restorer = Installer(target)
    restore(restorer)

    assert tsconfig.read_text(encoding='utf-8').startswith('{')
    cfg = json.loads((target.test_env / 'config.json').read_text(encoding='utf-8'))
    assert str(target.user) in cfg['pg_bin']
    assert str(target.root) in cfg['default_repo_hint']


def test_tools_includes_python_312_for_ci_test_env(tmp_path, monkeypatch):
    target = machine(tmp_path, 'pc-novo', 'restore', 'sistema')
    called = []

    def fake_cmd(args, *rest, **kwargs):
        called.append(list(args))

    monkeypatch.setattr(engine, 'command', fake_cmd)
    monkeypatch.setattr(Installer, 'remote_play_tools', Mock())
    # Evitar leitura real do winreg PATH
    import winreg
    fake_key = Mock(__enter__=Mock(return_value=Mock()), __exit__=Mock(return_value=False))
    monkeypatch.setattr(winreg, 'OpenKey', Mock(return_value=fake_key))
    monkeypatch.setattr(winreg, 'QueryValueEx', Mock(return_value=('C:\\Windows', 1)))

    Installer(target).tools()
    installed_ids = [args[args.index('--id') + 1] for args in called if '--id' in args]
    assert 'Python.Python.3.12' in installed_ids
