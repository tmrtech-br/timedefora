"""Fronteira JSON compartilhada pelas rotas, inclusive corpos sem schema."""
from json import JSONDecodeError

from fastapi import Request

from .text_validation import validate_text


async def validate_json_text(request: Request) -> None:
    content_type = request.headers.get('content-type')
    media_type = (content_type or '').split(';', 1)[0].strip().lower()
    # Mesma seleção de JSON do FastAPI; não consumir uploads/forms como JSON.
    if content_type and not (media_type == 'application/json' or
                             (media_type.startswith('application/') and media_type.endswith('+json'))):
        return
    try:
        payload = await request.json()  # Starlette reutiliza request._json já parseado.
    except (JSONDecodeError, UnicodeDecodeError):
        return  # A validação normal da rota mantém seu contrato de JSON malformado.
    validate_text(payload)
