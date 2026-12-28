"""Card 574: pacote de diagnóstico (cauda dos logs da API e do agente), só com partes seguras.

Nada é gravado em disco: o texto é montado na hora do pedido e some com a resposta.
"""
import logging
import logging.handlers
import os
import re
import sys
from datetime import datetime, timedelta

from ..core import endpoint_http, security
from ..core.db import all_, tx
from .log_redact import SafeFormatter, sanitize_text

LOG_ENV = 'API_LOG_FILE'
MAX_BYTES = 256 * 1024   # lido de cada arquivo
MAX_LINES = 2000         # entregue de cada arquivo
MAX_AGENTS = 3
AGENT_FILES = ('agent.log', 'agent-tecnico.log')
_STAMP = re.compile(r'^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d')
log = logging.getLogger('locaplay')


def configure_api_log() -> None:
    """Liga o arquivo de log da API quando o lançador informa o caminho. Sem o caminho, não grava nada."""
    loggers = [logging.getLogger(name) for name in ('app', 'locaplay', 'uvicorn.error')]
    for logger in loggers:
        for old in [h for h in logger.handlers if getattr(h, '_diagnostics', False)]:
            logger.removeHandler(old)
            old.close()
    path = os.getenv(LOG_ENV)
    if not path:
        return
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(path, maxBytes=2 * 1024 * 1024, backupCount=3, encoding='utf-8')
    except OSError as error:
        log.warning('log da API em arquivo indisponível: type=%s', type(error).__name__)
        return
    handler.setFormatter(SafeFormatter())
    handler._diagnostics = True
    # Sem handler na raiz, o Python já mostrava avisos e erros no stderr (que vira api-*.log). Um handler
    # nosso desliga isso, então o stderr precisa ser declarado. O uvicorn tem o dele.
    console = None
    if not logging.getLogger().handlers:
        console = logging.StreamHandler(sys.stderr)
        console.setLevel(logging.WARNING)
        console._diagnostics = True
    # `uvicorn.access` fica de fora: a URL pode levar token.
    for logger in loggers:
        logger.addHandler(handler)
        if logger.name != 'uvicorn.error':
            if console:
                logger.addHandler(console)
            if logger.level == logging.NOTSET:
                logger.setLevel(logging.INFO)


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


def _section(title: str, text: str | None, since: str, note: str = '') -> str:
    body = note if text is None else '\n'.join(_recent(text, since)) or 'Sem registros no período.'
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
                               order by created_at limit %s''', (MAX_AGENTS + 1,))
    targets = []
    for agent in agents:
        try:
            targets.append((agent['endpoint_url'], security.decrypt(agent['outbound_token_enc'])))
        except Exception:
            targets.append((agent['endpoint_url'], None))
    api_text, api_note = _api_log()
    parts = [f'Time de Fora — diagnóstico das últimas {hours} h\n'
             'Só entram dados técnicos; texto livre, nomes e valores são omitidos.\n',
             # O arquivo da API já é gravado sem dados (SafeFormatter).
             _section('API', api_text, since, api_note)]
    sources = ['api'] if api_text is not None else []
    for number, (endpoint, token) in enumerate(targets[:MAX_AGENTS], 1):
        files, note = _agent_logs(endpoint, token) if token else (None, 'Credencial do agente ilegível.')
        for name in AGENT_FILES:
            text = None if files is None else sanitize_text(str(files.get(name) or '')[-MAX_BYTES:])
            parts.append(_section(f'Agente {number}: {name}', text, since, note))
        if files is not None:
            sources.append(f'agente {number}')
    if len(targets) > MAX_AGENTS:
        parts.append(f'Há mais agentes cadastrados: só os {MAX_AGENTS} primeiros entraram.\n')
    return '\n'.join(parts), sources
