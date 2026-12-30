"""Contexto da requisição (ator, IP, request id) propagado para a auditoria do banco."""
from contextvars import ContextVar

from fastapi import Request

actor_id_var: ContextVar[str | None] = ContextVar('actor_id', default=None)
actor_ip_var: ContextVar[str | None] = ContextVar('actor_ip', default=None)
# O pedido veio pelo site, com o IP do visitante assinado (mesmo segredo nos dois lados).
client_signed_var: ContextVar[bool] = ContextVar('client_signed', default=False)
request_id_var: ContextVar[str | None] = ContextVar('request_id', default=None)
# Modelo da rota ("POST /sessions/{sid}/end"): nunca a URL real, para logs sem dados pessoais.
route_var: ContextVar[str | None] = ContextVar('route', default=None)


async def bind_route_context(request: Request) -> None:
    """Dependência async do app: grava o modelo da rota no contexto antes das threads do endpoint copiarem-no,
    para que o log de transação lenta diga qual handler a abriu (sem URL real nem identificadores)."""
    route = request.scope.get('route')
    template = getattr(route, 'path', None)
    if template:
        route_var.set(f'{request.method} {template}')
