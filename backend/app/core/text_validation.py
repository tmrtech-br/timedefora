"""Validação comum de texto, sem normalizar ou reproduzir entrada inválida."""
from .errors import AppError

INVALID_TEXT_MESSAGE = 'Os dados enviados contêm texto Unicode inválido.'


def invalid_text_error() -> AppError:
    return AppError(422, 'validation_error', INVALID_TEXT_MESSAGE)


def validate_text(value) -> None:
    """Valida chaves/valores JSON e sequências de parâmetros sem alterar Unicode válido.

    A pilha evita recursão Python; objetos compartilhados/cíclicos de chamadas diretas
    são visitados uma vez. JSON já decodifica pares válidos para um único code point.
    """
    pending = [value]
    seen = set()
    while pending:
        item = pending.pop()
        if isinstance(item, str):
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
