"""Toda captura de diagnóstico dos testes fica fora de agent/logs de produção."""
import pytest


@pytest.fixture(autouse=True)
def isolated_resume_diagnostics(monkeypatch, tmp_path):
    from consoleagent import resume_diagnostics
    monkeypatch.setattr(resume_diagnostics, 'LOG_ROOT', tmp_path / 'resume-logs')
    yield
    resume_diagnostics._queue.join()
