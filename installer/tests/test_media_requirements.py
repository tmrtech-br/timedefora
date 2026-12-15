"""Card #341: instalação limpa não herda a pilha de mídia de backup antigo."""
from pathlib import Path
from unittest.mock import Mock

import pytest

from installer import engine
from installer.engine import Installer, Settings, StageError


def test_environments_replaces_stale_requirements_from_versioned_source(tmp_path, monkeypatch):
    settings = Settings(tmp_path / 'backup', tmp_path / 'root', 'public-test-password',
                        'restore', tmp_path / 'user', tmp_path / 'local', tmp_path / 'roaming')
    canonical = Path(__file__).resolve().parents[2] / 'agent/requirements.txt'
    for relative in ('agent/requirements.txt', 'backend/requirements.txt', 'agent/painel/__main__.py'):
        target = settings.repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(canonical.read_text(encoding='utf-8') if relative == 'agent/requirements.txt' else '',
                          encoding='utf-8')
    settings.tdf.mkdir(parents=True, exist_ok=True)
    generated = settings.tdf / 'requirements-agente.txt'
    generated.write_text('aiortc>=1\nav>=14\n', encoding='utf-8')
    (settings.tdf / 'cloudflared.exe').touch()
    command = Mock()
    monkeypatch.setattr(engine, 'command', command)

    Installer(settings).environments()

    result = generated.read_text(encoding='utf-8').splitlines()
    expected = [line for line in canonical.read_text(encoding='utf-8').splitlines()
                if not line.lstrip().startswith('vgamepad')]
    assert result == expected
    pins = [line.split('#', 1)[0].strip() for line in result]
    for pin in ('av==18.1.1', 'pyOpenSSL==25.3.0', 'cryptography==46.0.7',
                'aioice==0.15.1', 'pylibsrtp==1.1.0'):
        assert pin in pins
    installs = [call.args[0] for call in command.call_args_list if 'install' in call.args[0]]
    assert len(installs) == 2
    assert installs[0][5] == generated


def test_missing_versioned_requirements_cannot_fall_back_to_backup(tmp_path, monkeypatch):
    settings = Settings(tmp_path / 'backup', tmp_path / 'root', 'public-test-password',
                        'restore', tmp_path / 'user', tmp_path / 'local', tmp_path / 'roaming')
    settings.tdf.mkdir(parents=True, exist_ok=True)
    stale = settings.tdf / 'requirements-agente.txt'
    stale.write_text('av>=14\n', encoding='utf-8')
    command = Mock()
    monkeypatch.setattr(engine, 'command', command)
    with pytest.raises(StageError, match='código clonado'):
        Installer(settings).environments()
    command.assert_not_called()
    assert stale.read_text(encoding='utf-8') == 'av>=14\n'
