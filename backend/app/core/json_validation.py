"""Fronteira JSON compartilhada pelas rotas, inclusive corpos sem schema."""
from fastapi import Request

from .body_limit import BODY_LIMIT_EXCEPTIONS
from .text_validation import validate_text


async def validate_json_text(request: Request) -> None:
    path = request.url.path.rstrip('/') or '/'
    for rule in BODY_LIMIT_EXCEPTIONS:
        if rule.limit is None and request.method in rule.methods and rule.pattern.match(path):
            # O handler precisa limitar seu stream antes de qualquer leitura/parse.
            return
    route = request.scope.get('route')
    if getattr(route, 'body_field', None) is None:
        # Não consumir um corpo que a rota ignora (ex.: logout). Parsers manuais,
        # como o webhook, permanecem responsáveis pelo seu próprio contrato.
        return
    content_type = request.headers.get('content-type')
    media_type = (content_type or '').split(';', 1)[0].strip().lower()
    # Mesma seleção de JSON do FastAPI; não consumir uploads/forms como JSON.
    if content_type and not (media_type == 'application/json' or
                             (media_type.startswith('application/') and media_type.endswith('+json'))):
        return
    try:
        payload = await request.json()  # Starlette reutiliza request._json já parseado.
    except (ValueError, RecursionError):
        return  # A validação normal da rota mantém seu contrato de JSON malformado.
    validate_text(payload)
