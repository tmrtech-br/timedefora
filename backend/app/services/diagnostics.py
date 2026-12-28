"""Card 574: pacote de diagnóstico (cauda dos logs da API e do agente), sempre redigido.

Nada é gravado em disco: o texto é montado na hora do pedido e some com a resposta.
"""
import logging
import logging.handlers
import os
import re
from datetime import datetime, timedelta

from ..core import endpoint_http, security
from ..core.db import all_, tx
from .log_redact import Redactor

LOG_ENV = 'API_LOG_FILE'
MAX_BYTES = 256 * 1024   # lido de cada arquivo
MAX_LINES = 2000         # entregue de cada arquivo
MAX_AGENTS = 3
AGENT_FILES = ('agent.log', 'agent-tecnico.log')
_STAMP = re.compile(r'^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d')
log = logging.getLogger('locaplay')


def configure_api_log() -> None:
    """Liga o arquivo de log da API quando o lançador informa o caminho. Sem o caminho, não grava nada."""
    path = os.getenv(LOG_ENV)
    if not path:
        return
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(path, maxBytes=2 * 1024 * 1024, backupCount=3, encoding='utf-8')
    except OSError as error:
        log.warning('log da API em arquivo indisponível: type=%s', type(error).__name__)
        return
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(name)s: %(message)s', '%Y-%m-%d %H:%M:%S'))
    # `uvicorn.access` fica de fora: a URL pode levar token.
    for name in ('locaplay', 'uvicorn.error'):
        logger = logging.getLogger(name)
        logger.addHandler(handler)
    if log.level == logging.NOTSET:
        log.setLevel(logging.INFO)


def _tail(path: str) -> str:
    with open(path, 'rb') as handle:
        size = handle.seek(0, os.SEEK_END)
        handle.seek(max(0, size - MAX_BYTES))
        data = handle.read(MAX_BYTES)
    if size > MAX_BYTES:
        data = data.partition(b'\n')[2]  # a primeira linha veio cortada e pode ser meio segredo
    return data.decode('utf-8', 'replace')


def _recent(text: str, since: str) -> list[str]:
    """Linhas a partir de `since`; linha sem data (traceback) acompanha a anterior."""
    kept, inside = [], False
    for line in text.splitlines():
        stamp = _STAMP.match(line)
        if stamp:
            inside = stamp.group(0) >= since
        if inside:
            kept.append(line)
    return kept[-MAX_LINES:]


def _section(title: str, text: str | None, since: str, redact: Redactor, note: str = '') -> str:
    if text is None:
        body = note
    else:
        # Redige o trecho inteiro antes de cortar as linhas, para o corte não partir um segredo.
        lines = _recent(redact(text), since)
        body = '\n'.join(lines) or 'Sem registros no período.'
    return f'===== {title} =====\n{body}\n'


def _api_log() -> tuple[str | None, str]:
    path = os.getenv(LOG_ENV)
    if not path:
        return None, 'Log da API em arquivo não está ligado neste servidor.'
    try:
        return _tail(path), ''
    except OSError:
        return None, 'Log da API ainda não existe.'


def _agent_logs(endpoint: str, token: str) -> tuple[dict | None, str]:
    try:
        response = endpoint_http.get(endpoint.rstrip('/') + '/v1/diagnostics/logs',
                                     headers={'Authorization': f'Bearer {token}'}, timeout=10)
        if response.status_code == 404:
            return None, 'Este agente ainda não envia logs: atualize o ConsoleAgent.'
        files = response.json()['files'] if response.status_code == 200 else None
        if not isinstance(files, dict):
            return None, f'O agente não entregou os logs (HTTP {response.status_code}).'
        return files, ''
    except Exception as error:  # agente fora do ar não impede o resto do pacote
        return None, f'Agente sem resposta ({type(error).__name__}).'


def build(hours: int) -> tuple[str, list[str]]:
    """Texto redigido e a lista das fontes incluídas."""
    # Relógio real, o mesmo que carimba os arquivos de log.
    since = (datetime.now() - timedelta(hours=hours)).strftime('%Y-%m-%d %H:%M:%S')
    with tx() as conn:
        agents = all_(conn, '''select endpoint_url, outbound_token_enc from console_agents
                               where not is_simulated and endpoint_url is not null and outbound_token_enc is not null
                               order by created_at limit %s''', (MAX_AGENTS,))
    targets = []
    for agent in agents:
        try:
            targets.append((agent['endpoint_url'], security.decrypt(agent['outbound_token_enc'])))
        except Exception:
            targets.append((agent['endpoint_url'], None))
    redact = Redactor([token for _, token in targets])
    api_text, api_note = _api_log()
    parts = [f'Time de Fora — diagnóstico das últimas {hours} h (dados pessoais e segredos mascarados)\n',
             _section('API', api_text, since, redact, api_note)]
    sources = ['api'] if api_text is not None else []
    for number, (endpoint, token) in enumerate(targets, 1):
        files, note = _agent_logs(endpoint, token) if token else (None, 'Credencial do agente ilegível.')
        for name in AGENT_FILES:
            text = None if files is None else str(files.get(name) or '')[-MAX_BYTES:]
            parts.append(_section(f'Agente {number}: {name}', text, since, redact, note))
        if files is not None:
            sources.append(f'agente {number}')
    return '\n'.join(parts), sources
