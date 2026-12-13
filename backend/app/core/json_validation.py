"""Fronteira HTTP compartilhada para entradas textuais (path, query, JSON e form)."""
from fastapi import Request, params

from .body_limit import BODY_LIMIT_EXCEPTIONS
from .text_validation import validate_text


async def validate_json_text(request: Request) -> None:
    path = request.url.path.rstrip('/') or '/'
    for rule in BODY_LIMIT_EXCEPTIONS:
        if rule.limit is None and request.method in rule.methods and rule.pattern.match(path):
            # O handler precisa limitar seu stream antes de qualquer leitura/parse.
            return
    validate_text((
        request.url.path,
        list(request.path_params.items()),
        list(request.query_params.multi_items()),
    ))
    route = request.scope.get('route')
    body_field = getattr(route, 'body_field', None)
    if body_field is None:
        # Não consumir um corpo que a rota ignora (ex.: logout). Parsers manuais,
        # como o webhook, permanecem responsáveis pelo seu próprio contrato.
        return
    content_type = request.headers.get('content-type')
    media_type = (content_type or '').split(';', 1)[0].strip().lower()
    if isinstance(body_field.field_info, params.Form):
        if media_type in ('multipart/form-data', 'application/x-www-form-urlencoded'):
            form = await request.form()  # Starlette reutiliza request._form já parseado.
            for key, value in form.multi_items():
                validate_text(key)
                if isinstance(value, str):
                    validate_text(value)
                elif getattr(value, 'filename', None) is not None:
                    validate_text(value.filename)
        return
    # Mesma seleção de JSON do FastAPI; não consumir uploads/forms como JSON.
    if content_type and not (media_type == 'application/json' or
                             (media_type.startswith('application/') and media_type.endswith('+json'))):
        return
    try:
        payload = await request.json()  # Starlette reutiliza request._json já parseado.
    except (ValueError, RecursionError):
        return  # A validação normal da rota mantém seu contrato de JSON malformado.
    validate_text(payload)
