"""Verificação de requisições de alteração iniciadas pela interface local."""
from __future__ import annotations


def valid_mutation(headers, allowed_hosts: set[str]) -> bool:
    """Exige origem exata e cabeçalho não simples, além do cookie da rota.

    A política CORS do painel não autoriza preflight de origens externas.
    O chamador continua responsável por conferir Host e autenticação.
    """
    origin = headers.get('Origin', '').lower()
    allowed = {f'http://{host.lower()}' for host in allowed_hosts}
    content_type = headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
    return (origin in allowed and content_type == 'application/json'
            and headers.get('X-Painel-Request') == '1')
