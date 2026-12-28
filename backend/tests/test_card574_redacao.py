"""Card 574: nenhum segredo ou dado pessoal (todos falsos) sai do diagnóstico, em nenhum caminho."""
import ast
import io
import logging
from pathlib import Path

import pytest

from app.services import diagnostics
from app.services.log_redact import SafeFormatter, sanitize_text

STAMP = '2026-12-28 10:11:12'
NPSSO = 'Ab3' * 21 + 'Z'
# (texto, pedaço que não pode sobrar). Inclui todas as formas apontadas pelas duas revisões.
LEAKS = [
    ('senha=Sup3rS3gredo!', 'Sup3rS3gredo'),
    (r'{\"password\": \"Fals0Senha!\"}', 'Fals0Senha'),
    (r'{\"refresh_token\":\"rt-abc.def\"}', 'rt-abc'),
    ('"ab\\"restoSecreto"', 'restoSecreto'),
    ('password=Fals0,Senha;resto', 'Senha'),
    ('password=ab&SegundaParte', 'SegundaParte'),
    ('password=[Fals0Senha', 'Fals0Senha'),
    ('tokens: ["XisFalso","yfalso"]', 'XisFalso'),
    ('senha: minha frase secreta', 'secreta'),
    ('a senha do cliente é Fals0Senha!', 'Fals0Senha'),
    ('full_name=Maria Falsa', 'Falsa'),
    ('nome: Maria Falsa Souza', 'Souza'),
    ("name='Maria Falsa'", 'Maria'),
    ('display_name=MariaFalsa', 'MariaFalsa'),
    ('"name": "Maria Falsa"', 'Maria'),
    ('event=profile.observed result=ok names=["JoaoFalso_BR", "OutraFalsa"]', 'JoaoFalso'),
    ('event=profile.observed result=ok names=["a result=segredofalso"]', 'segredofalso'),
    ('perfil "JoaoFalso_BR"', 'JoaoFalso'),
    ('event=x reason=ok pwd=segredofalso', 'segredofalso'),
    ('event=x pass=segredofalso', 'segredofalso'),
    ('event=x passcode: 998877', '998877'),
    ('event=x auth=segredofalso', 'segredofalso'),
    ('event=x session=segredofalso', 'segredofalso'),
    ('event=x lp_session=segredofalso', 'segredofalso'),
    ('event=x jwt=segredofalso', 'segredofalso'),
    ("cookies={'lp_session': 'segredofalso'}", 'segredofalso'),
    ('event=x mfa_code=123456', '123456'),
    ('event=x recovery_codes=abcd-efgh', 'abcd-efgh'),
    ('event=x code=4/0AfakeCode-xy', 'AfakeCode'),
    ('GET /auth/google/callback?code=4/0AfakeCode-xy', 'AfakeCode'),
    ('next=%2Fx%3Fpassword%3DFals0Senha%21', 'Fals0Senha'),
    ("input_value='Fals0Senha!'", 'Fals0Senha'),
    ('TokenError: Fals0Senha', 'Fals0Senha'),
    ("params=('Maria Falsa', '1990-01-01', 'Fals0Senha!')", 'Falsa'),
    ('npsso=' + NPSSO, NPSSO),
    (f'falha no login {NPSSO} recusado', NPSSO),
    ('Authorization: Bearer abc.def-123', 'abc.def'),
    ("(b'authorization', b'Token segredofalso')", 'segredofalso'),
    ('eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJtYXJpYSJ9.assinaturafalsa', 'eyJzdWIi'),
    ('GET /reset/TokenSemDigitoNenhumAquiFalso', 'SemDigito'),
    ('dsn postgresql://dono:S3nhaDoBanco@db.exemplo.com:5432/x', 'S3nhaDoBanco'),
    ('cliente fulano.teste@exemplo.com.br saiu', 'fulano.teste'),
    ('fulano.falso%40exemplo.com', 'fulano.falso'),
    ('CPF 123.456.789-09', '789-09'),
    ('CPF 123 456 789 09', '456 789'),
    ('CPF 12345678909', '12345678909'),
    ('CNPJ 12.345.678/0001-95', '0001-95'),
    ('(85) 3222-1111', '3222'),
    ('+55 85 3222 1111', '3222'),
    ('(85) 9 9876-5432', '9876'),
    ('+55 85 99876.5432', '99876'),
    ('85 3232 1234', '3232'),
    ('+1 415 555 2671', '555 2671'),
    ('cartao 4111 1111 1111 1111', '1111 1111'),
    ('cartao 4111-1111-1111-1111', '1111-1111'),
    ('event=x pin=1234', '1234'),
    ('account_id=AbCdEfGhIjk=', 'AbCdEfGhIjk'),
    ('console em 192.168.0.42', '192.168'),
    ('mac AA:BB:CC:DD:EE:FF', 'DD:EE'),
    ('endereco=Rua Falsa 123', 'Rua Falsa'),
    ('address: Rua das Flores Falsas 12', 'Flores'),
    ('birth_date=1990-01-31', '1990-01-31'),
    ('DETAIL: Failing row contains (1, Maria\nFalsa, 1990-01-01).', 'Falsa'),
    ('DETAIL: Key (full_name)=(Maria (Mel) Falsa) already exists.', 'Falsa'),
    ('invalid input syntax for type uuid: "Maria Falsa"', 'Maria'),
    ('-----BEGIN PRIVATE KEY-----\nMIIsegredofalso\n-----END PRIVATE KEY-----', 'segredofalso'),
    (r'File "C:\Users\joaofalso\app\x.py", line 3', 'joaofalso'),
    ('x' * 3000 + ' SegredoNoFim', 'SegredoNoFim'),
]


def api_output(*log_calls):
    """Passa chamadas de log pelo mesmo formatador do arquivo da API."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(SafeFormatter())
    logger = logging.getLogger('app.teste574')
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        for call in log_calls:
            call(logger)
    finally:
        logger.removeHandler(handler)
    return stream.getvalue()


@pytest.mark.parametrize('text,leak', LEAKS)
def test_nao_sai_pelo_log_do_agente(text, leak):
    for content in (f'{STAMP} INFO {text}', f'{STAMP},123 ERROR consoleagent.server: {text}',
                    f'{STAMP} ERROR x\nTraceback (most recent call last):\n  File "a.py", line 1, in f\n'
                    f'    valor = {text}\nValueError: {text}'):
        assert leak not in sanitize_text(content)


@pytest.mark.parametrize('text,leak', LEAKS)
def test_nao_e_gravado_no_log_da_api(text, leak):
    def with_exception(logger):
        try:
            raise ValueError(text)
        except ValueError:
            logger.exception('Erro não tratado (request_id=%s)', text)

    out = api_output(lambda log: log.warning('falha: %s', text), lambda log: log.warning('x reason=%s', text),
                     lambda log: log.warning('nome %s', [text]), with_exception)
    assert leak not in out
    assert 'ValueError' in out


@pytest.mark.parametrize('number', [12345678909, 85999998888, 87654321, 4111111111111111])
def test_numero_grande_nao_e_gravado(number):
    assert str(number) not in api_output(lambda log: log.warning('valor=%d', number))


def test_o_que_serve_para_investigar_continua_no_log_do_agente():
    sid = '11111111'
    content = (f'{STAMP} INFO event=video.ready console_id=- slug=jogo-x reservation={sid} session={sid} '
               'result=ok duration_ms=1234\n'
               f'{STAMP} ERROR consoleagent: falhou com texto livre\n'
               'Traceback (most recent call last):\n'
               '  File "E:\\LocadoraOnline\\agent\\consoleagent\\runtime.py", line 42, in start\n'
               '    link.start()\n'
               'aiortc.exceptions.InvalidStateError: detalhe')
    out = sanitize_text(content)
    assert f'{STAMP} INFO event=video.ready console_id=- slug=[..]' in out
    assert 'result=ok duration_ms=1234' in out and 'session=[id-' in out
    assert f'{STAMP} ERROR consoleagent: [texto omitido]' in out
    assert 'File "runtime.py", line 42, in start' in out and out.endswith('InvalidStateError')


def test_o_que_serve_para_investigar_continua_no_log_da_api():
    uid = '22222222-aaaa-bbbb-cccc-222222222222'

    def boom(logger):
        try:
            raise KeyError('unconfigured')
        except KeyError:
            logger.exception('Erro não tratado (request_id=%s)', uid)

    out = api_output(boom, lambda log: log.warning('Requisição lenta: method=%s route=%s status=%d duration_ms=%d',
                                                   'GET', '/sessions/{sid}', 502, 1234567),
                     lambda log: log.warning('Transação %s há %.1f s: type=%s', uid, 3.25, 'PoolTimeout'))
    assert 'Erro não tratado (request_id=[id-' in out and 'KeyError' in out and 'unconfigured' not in out
    assert 'line ' in out and 'in boom' in out
    assert 'method=GET route=/sessions/{sid} status=502 duration_ms=1234567' in out
    assert 'há 3.2 s: type=PoolTimeout' in out


def test_texto_de_biblioteca_nao_e_confiado():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(SafeFormatter())
    logger = logging.getLogger('uvicorn.error')
    logger.addHandler(handler)
    try:
        logger.error('Traceback...\nValueError: segredofalso')
    finally:
        logger.removeHandler(handler)
    assert 'segredofalso' not in stream.getvalue() and '[texto omitido]' in stream.getvalue()


def test_linha_gigante_nao_trava():
    import time
    for chunk in ('a', 'a=', 'event=', 'File "', '(Error', '%s'):
        started = time.monotonic()
        sanitize_text(f'{STAMP} INFO event=' + chunk * (256 * 1024 // len(chunk)))
        sanitize_text('Traceback (most recent call last):\n  File "' + chunk * (256 * 1024 // len(chunk)))
        assert time.monotonic() - started < 3, chunk


def test_chamadas_de_log_do_codigo_usam_texto_fixo():
    """O formatador confia no texto do nosso código: ele não pode ser montado com dados."""
    root = Path(diagnostics.__file__).resolve().parents[1]
    found = []
    for path in root.rglob('*.py'):
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name) and node.func.value.id.lower() in ('log', 'logger', '_log', 'logging')
                    and node.func.attr in ('debug', 'info', 'warning', 'error', 'exception', 'critical')):
                continue
            first = node.args[0] if node.args else None
            if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
                found.append((path.name, ast.unparse(node)))
    # Exceção conferida: resumo do worker, montado só com contadores e tempos.
    assert found == [('worker.py', 'log.warning(summary_line)')]
