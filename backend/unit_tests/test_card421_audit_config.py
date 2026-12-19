"""Configuração segura da retenção, sem acesso a banco."""
import os
import subprocess
import sys
from pathlib import Path


def _enabled(value):
    env = os.environ.copy()
    env['PYTHONPATH'] = str(Path(__file__).resolve().parents[1])
    env.pop('AUDIT_RETENTION_ENABLED', None)
    if value is not None:
        env['AUDIT_RETENTION_ENABLED'] = value
    return subprocess.check_output(
        [sys.executable, '-c', 'from app.config import settings; print(settings.audit_retention_enabled)'],
        env=env, text=True).strip()


def test_retention_worker_is_opt_in():
    assert _enabled(None) == 'False'
    assert _enabled('false') == 'False'
    assert _enabled('true') == 'True'
