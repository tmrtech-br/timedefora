"""Card 552: ruído no log do agente (acentos quebrados e aviso de chiaki-ng a cada boot)."""
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from consoleagent import __main__ as entry

AGENT = Path(__file__).resolve().parents[1]


def test_saida_redirecionada_sai_em_utf8(tmp_path):
    """O painel redireciona a saída do agente para arquivo e lê como UTF-8; no Windows o padrão seria cp1252."""
    env = dict(os.environ, PYTHONUTF8='0', PYTHONIOENCODING='cp1252')
    out = subprocess.run([sys.executable, '-m', 'consoleagent', '--config', str(tmp_path / 'ausente.json'), '--check', 'X'],
                         cwd=AGENT, env=env, capture_output=True, timeout=60)
    assert out.returncode == 2
    texto = (out.stdout + out.stderr).decode('utf-8')      # cp1252 quebraria aqui
    assert any(c in texto for c in 'áãçéíóú')


def test_boot_so_cita_chiaki_quando_existe():
    assert entry.chiaki_note(SimpleNamespace(chiaki_found=False)) == ''
    assert entry.chiaki_note(SimpleNamespace(chiaki_found=True)) == ' · chiaki-ng encontrado'
