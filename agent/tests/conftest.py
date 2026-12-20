"""Toda captura de diagnóstico dos testes fica fora de agent/logs e %LOCALAPPDATA% de produção."""
import pytest


@pytest.fixture(autouse=True)
def isolated_resume_diagnostics(monkeypatch, tmp_path_factory):
    from consoleagent import resume_diagnostics
    env_root = tmp_path_factory.mktemp('agent-test-env')
    local_app = env_root / 'localappdata'
    roaming_app = env_root / 'appdata'
    local_app.mkdir(parents=True, exist_ok=True)
    roaming_app.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('LOCALAPPDATA', str(local_app))
    monkeypatch.setenv('APPDATA', str(roaming_app))
    monkeypatch.setattr(resume_diagnostics, 'LOG_ROOT', env_root / 'resume-logs')
    yield
    resume_diagnostics._queue.join()
