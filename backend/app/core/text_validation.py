"""Validação comum de texto, sem normalizar ou reproduzir entrada inválida."""
from .errors import AppError

INVALID_TEXT_MESSAGE = 'Os dados enviados contêm texto Unicode inválido.'


def invalid_text_error() -> AppError:
    return AppError(422, 'validation_error', INVALID_TEXT_MESSAGE)


def validate_text(value) -> None:
    """Valida chaves/valores JSON e entradas textuais sem alterar Unicode válido.

    Rejeita byte NUL (\\x00) e surrogates solitários. A pilha evita recursão Python;
    objetos compartilhados/cíclicos de chamadas diretas são visitados uma vez.
    """
    pending = [value]
    seen = set()
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            if '\x00' in item:
                raise invalid_text_error()
            try:
                item.encode('utf-8', 'strict')
            except UnicodeEncodeError:
                raise invalid_text_error() from None
        elif isinstance(item, (dict, list, tuple)):
            identity = id(item)
            if identity in seen:
                continue
            seen.add(identity)
            if isinstance(item, dict):
                pending.extend(item.keys())
                pending.extend(item.values())
            else:
                pending.extend(item)
