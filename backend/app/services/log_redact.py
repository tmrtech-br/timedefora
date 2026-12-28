"""Card 574: o que pode sair de um log no diagnóstico.

Fecha por padrão: não se tenta reconhecer segredo (sempre escapa algum formato). Só sai o que é
reconhecidamente técnico: data, nível, módulo, o texto fixo escrito no código, números pequenos,
códigos em campos conhecidos, tipo da exceção e arquivo/linha/função. Todo o resto é omitido.
"""
import hashlib
import logging
import re
import traceback

MAX_LINE = 2000
OMITTED = '[..]'
TEXT_OMITTED = '[texto omitido]'

# Campos cujo valor é um código escrito pelo próprio programa.
CODE_KEYS = {'event', 'type', 'tipo', 'method', 'route', 'rota', 'code', 'codigo', 'status', 'http_status', 'action',
             'acao', 'reason', 'motivo', 'origin', 'origem', 'etapa', 'step', 'stage', 'result', 'resultado', 'kind',
             'handler', 'sqlstate', 'outcome', 'causa', 'state', 'estado', 'tipo_erro', 'error_type', 'metric'}
# Campos que levam identificador: saem como apelido.
ID_KEYS = {'console', 'console_id', 'reservation', 'reservation_id', 'session', 'session_id', 'sessao', 'request_id',
           'incident_id'}
# Campos numéricos (além dos que terminam em _ms ou _s).
NUMBER_KEYS = {'status', 'http_status', 'attempt', 'attempts', 'tentativa', 'generation', 'geracao', 'count', 'size',
               'max_size', 'waiting', 'available', 'fps', 'width', 'height', 'samples', 'ticks', 'lines'}

_CODE = re.compile(r'(?:[a-z]+\d{0,2}(?:[_.\-][a-z]+\d{0,2})*|[A-Z][A-Za-z]*(?:Error|Exception|Timeout|Warning)|'
                   r'GET|POST|PUT|PATCH|DELETE|(?:/(?:[a-z_\-]+|\{[a-z_]+\}))+/?|[0-9]{5}|[0-9]{2}[A-Z][0-9]{2})')
_UUID = re.compile(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}')
_SHORT_ID = re.compile(r'[0-9a-f]{8}')
_NUMBER = re.compile(r'\d{1,7}(?:\.\d{1,3})?')


def alias(value: str) -> str:
    """Apelido estável do identificador (pelos 8 primeiros caracteres, que é o que o agente grava)."""
    return f"[id-{hashlib.sha256(value[:8].lower().encode()).hexdigest()[:8]}]"


def _number_key(key: str) -> bool:
    return key in NUMBER_KEYS or key.endswith(('_ms', '_s'))


def safe_value(key: str, value: str) -> str:
    """Valor de um `campo=valor`; o que não se encaixa na regra do campo é omitido."""
    if _UUID.fullmatch(value) or (key in ID_KEYS and _SHORT_ID.fullmatch(value)):
        return alias(value)
    if _number_key(key) and _NUMBER.fullmatch(value):
        return value
    if key in CODE_KEYS and len(value) <= 60 and _CODE.fullmatch(value):
        return value
    return '-' if value == '-' else OMITTED


# ------------------------------------------------------------------ linhas já gravadas (agente)
_HEADER = re.compile(r'(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)(?:,\d+)? (DEBUG|INFO|WARNING|ERROR|CRITICAL) '
                     r'(?:((?:consoleagent|uvicorn|aiortc|aioice|asyncio|httpx|httpcore|pyremoteplay|fastapi|starlette)'
                     r'(?:\.[a-z_]+)*): )?(.*)')
_PAIR = re.compile(r'([a-z_]+)=([^\s\[\]{}"\'=]*)(?: |$)')
_FRAME = re.compile(r'\s*File "[^"\n]*?([\w\-]+\.py)", line (\d{1,6}), in (<?[A-Za-z_]\w*>?)\s*')
_EXCEPTION = re.compile(r'(?:[a-z_]+\.)*([A-Z][A-Za-z]*(?:Error|Exception|Timeout|Interrupt|Exit|Warning|Group))(?::.*)?')
_TRACE_MARKS = {'Traceback (most recent call last):',
                'During handling of the above exception, another exception occurred:',
                'The above exception was the direct cause of the following exception:'}


def _event(message: str) -> str:
    """Campos de uma linha `event=...`; para no primeiro trecho que não seja `campo=valor` simples."""
    if not message.startswith('event='):
        return TEXT_OMITTED
    parts, position = [], 0
    while position < len(message):
        match = _PAIR.match(message, position)
        if not match:
            break
        key, value = match.groups()
        parts.append(f'{key}={safe_value(key, value)}')
        position = match.end()
    if position < len(message):
        parts.append(TEXT_OMITTED)
    return ' '.join(parts)


def sanitize_text(text: str) -> str:
    """Refaz o arquivo de log só com as partes seguras. Linha que não se reconhece é descartada."""
    out, tracing = [], False
    for line in text.splitlines():
        line = line[:MAX_LINE]  # linha gigante não é registro útil e faria as expressões levarem minutos
        header = _HEADER.fullmatch(line)
        if header:
            stamp, level, logger, message = header.groups()
            tracing = False
            out.append(f"{stamp} {level} {logger + ': ' if logger else ''}{_event(message)}")
        elif line in _TRACE_MARKS:
            tracing = True
            out.append(line)
        elif tracing and (frame := _FRAME.fullmatch(line)):
            out.append('  File "{}", line {}, in {}'.format(*frame.groups()))
        elif tracing and (error := _EXCEPTION.fullmatch(line)):
            out.append(error.group(1))
    return '\n'.join(out)


# ------------------------------------------------------------------ escrita do log da API
_SPEC = re.compile(r'%(?:\((\w+)\))?([-#0 +]*\d*(?:\.\d+)?)([sdirfFxXeEgGa%])')
_LABEL = re.compile(r'(\w+)\s*[=:]\s*$')


def _argument(value, label: str, spec: str) -> str:
    if value is None or isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        # Número grande pode ser documento, telefone ou senha numérica.
        limit = 10_000_000 if label.endswith(('_ms', '_s')) else 100_000
        if not abs(value) < limit:
            return OMITTED
        return ('%' + spec) % value
    text = str(value)
    if _UUID.fullmatch(text):
        return alias(text)
    return safe_value(label, text)


def _render(template: str, args) -> str:
    """Aplica o texto fixo do código, trocando cada argumento pela versão segura."""
    if not args:
        return template
    values = iter(args if isinstance(args, tuple) else (args,))
    out, position = [], 0
    for match in _SPEC.finditer(template):
        out.append(template[position:match.start()])
        position = match.end()
        name, flags, kind = match.groups()
        if kind == '%':
            out.append('%')
            continue
        label = _LABEL.search(template[:match.start()])
        value = args.get(name) if name else next(values, None)
        out.append(_argument(value, name or (label.group(1) if label else ''), flags + kind))
    out.append(template[position:])
    return ''.join(out)


def _frames(error: BaseException) -> list[str]:
    lines = []
    for frame in traceback.extract_tb(error.__traceback__):
        parts = frame.filename.replace('\\', '/').split('/')
        # Só o caminho dentro do código ou da biblioteca: o começo pode ter o nome do usuário do PC.
        roots = [i for i, part in enumerate(parts) if part in ('app', 'site-packages', 'Lib')]
        name = '/'.join(parts[roots[-1]:] if roots else parts[-1:])
        lines.append(f'  File "{name}", line {frame.lineno}, in {frame.name}')
    return lines


def _exception(error: BaseException) -> list[str]:
    chain, seen = [], set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        chain.append(error)
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    lines = []
    for item in reversed(chain):
        lines += ['Traceback (most recent call last):', *_frames(item), type(item).__name__]
    return lines


class SafeFormatter(logging.Formatter):
    """Grava o log da API já sem dados: o arquivo nunca guarda o texto bruto."""

    def format(self, record: logging.LogRecord) -> str:
        template = record.msg
        if not isinstance(template, str):
            message = TEXT_OMITTED
        elif record.name.split('.')[0] in ('app', 'locaplay'):
            # Nosso código passa texto fixo + argumentos (há um teste que garante isso).
            message = _render(template, record.args)
        else:
            # Biblioteca pode montar o texto com os dados dentro.
            message = template.strip() if template.strip() == 'Exception in ASGI application' else TEXT_OMITTED
        lines = [f"{self.formatTime(record, '%Y-%m-%d %H:%M:%S')} {record.levelname} {record.name}: {message}"]
        if record.exc_info and record.exc_info[1] is not None:
            lines += _exception(record.exc_info[1])
        return '\n'.join(lines)
