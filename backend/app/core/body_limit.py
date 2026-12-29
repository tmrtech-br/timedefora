"""Teto global de tamanho do corpo das requisições HTTP (middleware ASGI puro).

Sem este teto, o FastAPI/uvicorn lê e faz o parse de qualquer corpo antes de validar `max_length`
(ex.: `/auth/login`, `/auth/register`, `/auth/password/*`, que são públicas). Aqui o corpo é limitado
em bytes, antes de qualquer parse:

1. `Content-Length` acima do teto -> 413 imediato, sem chamar a aplicação nem ler o corpo.
2. Sem `Content-Length` (chunked) ou com valor falso -> os bytes realmente recebidos são contados e,
   ao ultrapassar o teto, a resposta 413 é enviada na hora e o resto do corpo NÃO é lido.

A resposta usa o mesmo formato de erro da API (`{detail, code}`) e nunca repete o corpo recebido.
Somente requisições HTTP (`scope['type'] == 'http'`) são limitadas: WebSocket, lifespan e respostas em
streaming (SSE/arquivos) não são afetados.

Não use `BaseHTTPMiddleware` aqui: ele não consegue interromper a leitura do corpo no meio do stream.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from starlette.requests import ClientDisconnect

KIB = 1024
MIB = 1024 * KIB

# Teto padrão (configurável por MAX_REQUEST_BODY_BYTES em `Settings.max_request_body_bytes`).
DEFAULT_MAX_BODY_BYTES = 64 * KIB
# Folga para fronteiras, cabeçalhos de parte e campos extras de um multipart/form-data.
MULTIPART_OVERHEAD = 64 * KIB

ERROR_CODE = 'payload_too_large'


@dataclass(frozen=True)
class BodyLimitRule:
    """Exceção ao teto padrão para uma rota (método + caminho exato, sem barra final)."""
    methods: frozenset[str]
    pattern: re.Pattern[str]
    # Teto próprio em bytes. `None` = o middleware não limita; a própria rota aplica o teto dela.
    limit: int | None
    reason: str


def _rule(methods: str, regex: str, limit: int | None, reason: str) -> BodyLimitRule:
    return BodyLimitRule(frozenset(methods.split('|')), re.compile(regex), limit, reason)


# --- Exceções ao teto padrão. TODA rota que recebe upload/corpo grande deve estar nesta lista, ---
# --- com o teto próprio e o motivo. Os valores de arquivo/imagem são conferidos por testes     ---
# --- contra as constantes dos serviços (backend/tests/test_body_limit.py).                      ---
BODY_LIMIT_EXCEPTIONS: tuple[BodyLimitRule, ...] = (
    _rule('POST', r'^/agents/ps5-disconnect-screen$', 300 * KIB,
          'Análise pontual: imagem em base64 e campos de identificação do evento.'),
    # routers/me.py `upload_avatar`: arquivo de até 2 MiB (multipart).
    _rule('POST', r'^/me/avatar$', 2 * MIB + MULTIPART_OVERHEAD,
          'Upload do avatar do perfil: arquivo de até 2 MiB + multipart.'),
    # routers/play.py `upload_ticket_attachment`: imagem de até MAX_ATTACHMENT_BYTES (1 MiB) por requisição.
    _rule('POST', r'^/support/tickets/[^/]+/attachments$', 1 * MIB + MULTIPART_OVERHEAD,
          'Anexo de imagem do chamado de suporte: até 1 MiB + multipart.'),
    # routers/launch_scripts.py: roteiros de abertura de jogo com até 8 imagens PNG de 300 KB em base64
    # (8 * 400 000 = ~3,2 MB) + passos. Mesmas rotas para dono (/owner) e administração (/admin).
    _rule('PUT', r'^/(?:owner|admin)/consoles/[^/]+/launch-scripts/[^/]+$', 4 * MIB,
          'Salvar roteiro de abertura com imagens de referência em base64 (até 8 x 300 KB).'),
    _rule('POST', r'^/(?:owner|admin)/consoles/[^/]+/launch-scripts/[^/]+/test$', 4 * MIB,
          'Testar roteiro de abertura com imagens de referência em base64 (até 8 x 300 KB).'),
    # routers/admin.py `PUT /admin/notification-templates/{tid}`: body_text (10 000) + body_html (20 000)
    # caracteres; em UTF-8/JSON escapado podem passar de 64 KiB.
    _rule('PUT', r'^/admin/notification-templates/[^/]+$', 256 * KIB,
          'Modelo de notificação: texto de até 10 000 + HTML de até 20 000 caracteres (UTF-8/JSON escapado).'),
    # routers/admin.py `POST /admin/policies` e `PUT /admin/policies/{id}`: texto integral de política/termos.
    _rule('POST', r'^/admin/policies$', 256 * KIB,
          'Texto integral de política/termos publicado pela administração (campo sem max_length).'),
    _rule('PUT', r'^/admin/policies/[^/]+$', 256 * KIB,
          'Edição de rascunho de política/termos pela administração (até 50 000 caracteres).'),
    # routers/play.py `mp_webhook`: já lê o corpo em streaming e corta em 64 KiB (413 `payload_too_large`),
    # contando a cota de rejeição do webhook. Mantido fora do middleware para não mudar esse contrato.
    _rule('POST', r'^/webhooks/mercadopago$', None,
          'Webhook do Mercado Pago: a própria rota aplica o teto de 64 KiB em streaming.'),
    _rule('POST', r'^/webhooks/stripe$', None,
          'Webhook do Stripe: a própria rota aplica o teto de 64 KiB em streaming.'),
)


def _format_limit(limit: int) -> str:
    if limit >= MIB and limit % MIB == 0:
        return f'{limit // MIB} MiB'
    if limit >= KIB and limit % KIB == 0:
        return f'{limit // KIB} KiB'
    return f'{limit} bytes'


def too_large_payload(limit: int) -> bytes:
    """Corpo JSON do 413. Só informa o teto; nunca repete nada do que o cliente enviou."""
    return json.dumps({
        'detail': f'O corpo da requisição excede o limite de {_format_limit(limit)}.',
        'code': ERROR_CODE,
    }, ensure_ascii=False).encode('utf-8')


class BodyLimitMiddleware:
    def __init__(self, app, max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
                 exceptions: tuple[BodyLimitRule, ...] = BODY_LIMIT_EXCEPTIONS):
        if max_body_bytes < 1:
            raise ValueError('max_body_bytes deve ser positivo.')
        self.app = app
        self.max_body_bytes = max_body_bytes
        self.exceptions = exceptions

    def limit_for(self, method: str, path: str) -> int | None:
        path = path.rstrip('/') or '/'
        for rule in self.exceptions:
            if method in rule.methods and rule.pattern.match(path):
                return rule.limit
        return self.max_body_bytes

    @staticmethod
    def declared_length(scope, limit: int) -> int | None:
        """Maior tamanho declarado, saturado em limit + 1, sem converter inteiros ilimitados."""
        values = []
        for name, value in scope.get('headers') or ():
            if name == b'content-length':
                text = value.strip()
                if text.isdigit() and text.isascii():
                    text = text.lstrip(b'0') or b'0'
                    ceiling = str(limit).encode('ascii')
                    if len(text) > len(ceiling) or (len(text) == len(ceiling) and text > ceiling):
                        return limit + 1
                    values.append(int(text))
        return max(values) if values else None

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            await self.app(scope, receive, send)
            return
        limit = self.limit_for(scope.get('method', 'GET').upper(), scope.get('path', ''))
        if limit is None:
            await self.app(scope, receive, send)
            return

        state = {'received': 0, 'response_started': False, 'rejected': False}

        async def reject() -> None:
            state['rejected'] = True
            payload = too_large_payload(limit)
            await send({'type': 'http.response.start', 'status': 413, 'headers': [
                (b'content-type', b'application/json'),
                (b'content-length', str(len(payload)).encode('ascii')),
                # O resto do corpo não será lido: não reaproveite a conexão.
                (b'connection', b'close'),
            ]})
            await send({'type': 'http.response.body', 'body': payload})

        declared = self.declared_length(scope, limit)
        if declared is not None and declared > limit:
            # Nada é lido nem entregue à aplicação.
            await reject()
            return

        async def limited_receive():
            if state['rejected']:
                return {'type': 'http.disconnect'}
            message = await receive()
            if message['type'] != 'http.request':
                return message
            state['received'] += len(message.get('body') or b'')
            if state['received'] > limit:
                if state['response_started']:
                    # Resposta já iniciada: não dá para trocar o status; apenas interrompe a leitura.
                    return {'type': 'http.disconnect'}
                # Envia o 413 agora e finge desconexão: a aplicação (ou o FastAPI, que converte qualquer
                # falha de leitura em 400) para de ler, e o `send` filtrado abaixo descarta o que vier depois.
                await reject()
                return {'type': 'http.disconnect'}
            return message

        async def limited_send(message):
            if state['rejected']:
                return
            if message['type'] == 'http.response.start':
                state['response_started'] = True
            await send(message)

        try:
            await self.app(scope, limited_receive, limited_send)
        except ClientDisconnect:
            # Request.stream() pode propagar a desconexão sintética após o 413 já enviado.
            if not state['rejected']:
                raise
