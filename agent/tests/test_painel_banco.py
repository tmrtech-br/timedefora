"""MEL-0136: conexões do banco no painel local (sem rede: runner e senha falsos)."""
import json
import subprocess
from types import SimpleNamespace

from painel import banco

LAUNCHER = '$env:DATABASE_URL = "postgresql://postgres.abc123:${encoded}@aws-1-sa-east-1.pooler.supabase.com:5432/postgres?sslmode=require"\n'


def test_parse_launcher_and_url_uses_transaction_port():
    parsed = banco.parse_launcher(LAUNCHER)
    assert parsed == ('postgres.abc123', 'aws-1-sa-east-1.pooler.supabase.com', 'postgres')
    url = banco.build_url(*parsed, 'p@ss/w:rd')
    assert url == 'postgresql://postgres.abc123:p%40ss%2Fw%3Ard@aws-1-sa-east-1.pooler.supabase.com:6543/postgres?sslmode=require'


def test_parse_launcher_missing_line():
    assert banco.parse_launcher('nada aqui') is None


def _setup(monkeypatch, tmp_path, stdout, captured):
    (tmp_path / 'api-venv' / 'Scripts').mkdir(parents=True)
    (tmp_path / 'api-venv' / 'Scripts' / 'python.exe').write_text('')
    (tmp_path / 'Iniciar-Api.ps1').write_text(LAUNCHER, encoding='utf-8')
    monkeypatch.setattr(banco, 'HOME', tmp_path)
    monkeypatch.setattr(banco, '_password', lambda: 'segredo')

    def fake_run(args, **kwargs):
        captured['args'], captured['env'] = args, kwargs['env']
        return SimpleNamespace(stdout=stdout, returncode=0)
    monkeypatch.setattr(banco.subprocess, 'run', fake_run)


def test_release_clamps_minutes_and_keeps_password_off_argv(monkeypatch, tmp_path):
    captured = {}
    _setup(monkeypatch, tmp_path, json.dumps({'ok': True, 'encerradas': 3, 'minutos': 120}), captured)
    result = banco.liberar(9999)
    assert result['encerradas'] == 3
    assert captured['args'][-2:] == ['release', '120']
    assert 'segredo' not in ' '.join(captured['args'])
    assert 'segredo' in captured['env']['DATABASE_URL']
    assert ':6543/' in captured['env']['DATABASE_URL']
    assert banco.liberar('abc') and captured['args'][-1] == '10'


def test_status_parses_last_json_line(monkeypatch, tmp_path):
    captured = {}
    _setup(monkeypatch, tmp_path, 'aviso\n' + json.dumps({'ok': True, 'em_uso': 6, 'por_estado': []}), captured)
    assert banco.consultar()['em_uso'] == 6
    assert captured['args'][-1] == 'status'


def test_timeout_and_garbage(monkeypatch, tmp_path):
    captured = {}
    _setup(monkeypatch, tmp_path, 'lixo', captured)
    assert banco.consultar()['ok'] is False

    def boom(args, **kwargs):
        raise subprocess.TimeoutExpired(args, 1)
    monkeypatch.setattr(banco.subprocess, 'run', boom)
    assert 'a tempo' in banco.consultar()['erro']


def test_missing_install(monkeypatch, tmp_path):
    monkeypatch.setattr(banco, 'HOME', tmp_path)
    assert banco.consultar()['ok'] is False
