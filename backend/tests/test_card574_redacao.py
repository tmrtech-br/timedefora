"""Card 574: nenhum segredo ou dado pessoal (todos falsos) sobrevive à redação do diagnóstico."""
import time

import pytest

from app.services.log_redact import Redactor

FAKE_JWT = 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NSJ9.c2lnbmF0dXJhLWZhbHNhLTEyMzQ1'
NPSSO = 'Ab3' * 21 + 'Z'
LEAKS = [
    ('senha=Sup3rS3gredo!', 'Sup3rS3gredo'),
    ('{"password": "minha senha com espaco"}', 'com espaco'),
    ("{'RP-Key': 'a1b2c3d4'}", 'a1b2c3d4'),
    ('regist_key: deadbeef', 'deadbeef'),
    (f'npsso={NPSSO}', NPSSO),
    (f'falha no login {NPSSO} recusado', NPSSO),
    ('Authorization: Bearer abc.def-123', 'abc.def'),
    ('header Bearer tokencurto1', 'tokencurto1'),
    ('Cookie: session=abc123; csrf=zzz999', 'zzz999'),
    (f'recebido {FAKE_JWT}', 'c2lnbmF0dXJh'),
    ('dsn postgresql://dono:S3nhaDoBanco@db.exemplo.com:5432/x?sslmode=require', 'S3nhaDoBanco'),
    ('GET https://exemplo.com/callback?code=v3.abcdef', 'v3.abcdef'),
    ('cliente fulano.teste+1@exemplo.com.br saiu', 'fulano.teste'),
    ('CPF 123.456.789-09 recusado', '123.456.789-09'),
    ('CPF 12345678909 recusado', '12345678909'),
    ('CNPJ 12.345.678/0001-95', '0001-95'),
    ('ligar (85) 99876-5432', '99876-5432'),
    ('pix_key: +5585998765432', '998765432'),
    ('chave pix 8f14e45f-ceea-467f-9c7a-1234567890ab', '1234567890ab'),
    ('PIN 87654321 informado', '87654321'),
    ('pin=1234', '1234'),
    ('account_id=AbCdEfGhIjk=', 'AbCdEfGhIjk'),
    ('conta AbCdEfGhIjk= vinculada', 'AbCdEfGhIjk'),
    ('online_id: JogadorFalso', 'JogadorFalso'),
    ('username=joao_silva', 'joao_silva'),
    ('console em 192.168.0.42:9295', '192.168.0.42'),
    ('mac AA:BB:CC:DD:EE:FF', 'DD:EE:FF'),
    ('ipv6 fe80::1ff:fe23:4567:890a', '4567:890a'),
    (r'File "C:\Users\joao\app\x.py", line 3', 'joao'),
    ('DETAIL: Failing row contains (1, Maria Falsa, 1990-01-01).', 'Maria Falsa'),
    ('DETAIL: Key (full_name)=(Maria Falsa) already exists.', 'Maria Falsa'),
    ('-----BEGIN PRIVATE KEY-----\nMIIabc\nlinha2\n-----END PRIVATE KEY-----', 'linha2'),
    ('-----BEGIN PRIVATE KEY-----\ncortado sem fim', 'cortado'),
]


@pytest.mark.parametrize('line,leak', LEAKS)
def test_segredo_falso_nao_sobrevive(line, leak):
    assert leak not in Redactor()(line)


def test_valor_de_segredo_do_ambiente_sai_mesmo_solto(monkeypatch):
    monkeypatch.setenv('APP_SECRET_KEY', 'palavra-solta-sem-formato')
    monkeypatch.setenv('DATABASE_URL', 'postgresql://u:senhacurta@host/db')
    out = Redactor(['token-do-agente'])('erro palavra-solta-sem-formato senhacurta token-do-agente')
    assert out == 'erro [segredo] [segredo] [segredo]'


def test_o_que_serve_para_investigar_continua_legivel():
    line = ('2026-12-28 10:11:12,345 ERROR locaplay: Erro não tratado\n'
            'File "E:\\app\\services\\sessions.py", line 684, in session_state\n'
            "KeyError: 'unconfigured'\n"
            'event=webrtc.request status=502 duration_ms=1234')
    assert Redactor()(line) == line


def test_mesmo_identificador_vira_o_mesmo_apelido():
    a, b = '11111111-2222-3333-4444-555555555555', '99999999-2222-3333-4444-555555555555'
    assert Redactor()(f'sessao {a} console {b} sessao {a}') == 'sessao [id-1] console [id-2] sessao [id-1]'


@pytest.mark.parametrize('chunk', ['a', 'a.', 'key', 'a1', '1', 'Key (', 'a@b', '12 ', 'a:', 'cookie ', 'senha=', '-----BEGIN A-----'])
def test_linha_gigante_nao_trava(chunk):
    text = chunk * (256 * 1024 // len(chunk))
    started = time.monotonic()
    Redactor()(text)
    assert time.monotonic() - started < 3


def test_linha_longa_e_cortada_sem_deixar_meio_segredo():
    line = 'palavra ' * 249 + 'maria.falsa@exemplo.com fim ' + 'resto ' * 100
    out = Redactor()(line)
    assert 'maria' not in out and out.endswith('[linha cortada]')
