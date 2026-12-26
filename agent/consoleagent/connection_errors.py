"""Mapeamento de códigos de erro de conexão Remote Play para causa provável e próximo passo."""
from __future__ import annotations

import re

# Tabela única: código RP-Application-Reason -> (causa provável, próximo passo para o operador)
CONNECTION_ERRORS: dict[int, tuple[str, str]] = {
    0x80108B10: (
        'Já existe outra sessão de Uso Remoto conectada ou não encerrada no console (0x80108B10 / B10).',
        'Feche o Uso Remoto em outro aparelho; se não houver nenhum, aguarde cerca de 2 minutos sem clicar novamente e tente de novo (ou desligue o PS5 por completo e ligue novamente).',
    ),
    0x80108B11: (
        'Versão do protocolo de Uso Remoto incompatível entre o agente e o console (0x80108B11 / B11).',
        'Confira se o console e o ConsoleAgent estão atualizados e tente novamente; se persistir, desligue o PS5 por completo e ligue novamente.',
    ),
    0x80108B12: (
        'O console recusou a inicialização do Uso Remoto por estado transitório, sessão ou perfil não liberado no PS5 (0x80108B12 / B12).',
        'Aguarde cerca de 2 minutos sem clicar novamente e tente de novo; se persistir, tente trocar de perfil no console ou desligue o PS5 por completo e ligue novamente.',
    ),
    0x80108B13: (
        'O console ainda está ocupado liberando a sessão de Uso Remoto anterior (0x80108B13 / B13).',
        'Não clique novamente de imediato: aguarde cerca de 2 minutos para o console liberar a sessão e tente de novo; se continuar, desligue o PS5 por completo e ligue novamente.',
    ),
    0x80108B15: (
        'O serviço de Uso Remoto travou no console (0x80108B15 / B15).',
        'Desligue o PS5 por completo (não apenas repouso) e ligue novamente antes de tentar outra conexão.',
    ),
    0x80108B26: (
        'O console recusou a sessão do Uso Remoto por estado pendente ou incompatível após tentativa anterior (0x80108B26 / B26).',
        'Aguarde cerca de 2 minutos sem clicar novamente e tente de novo; se persistir, desligue o PS5 por completo e ligue novamente (ou tente trocar de perfil).',
    ),
}

_SHORT_CODES: dict[str, int] = {
    'B10': 0x80108B10,
    'B11': 0x80108B11,
    'B12': 0x80108B12,
    'B13': 0x80108B13,
    'B15': 0x80108B15,
    'B26': 0x80108B26,
}

# Recusas em que o console ainda não liberou a sessão: insistir prolonga o problema.
BUSY_CODES = frozenset({0x80108B10, 0x80108B12, 0x80108B13, 0x80108B26})

_HEX_RE = re.compile(r'(?:0x)?(80108[bB][0-9a-fA-F]{2})\b')
_DEC_UNKNOWN_RE = re.compile(r'Unknown Error type:\s*(\d+)\b', re.IGNORECASE)
_SHORT_RE = re.compile(r'(?:RP-Application-Reason\s*:\s*|\b)(B[0-9a-fA-F]{2})\b', re.IGNORECASE)
_BUSY_WORD_RE = re.compile(r'\bbusy\b', re.IGNORECASE)


def _format_entry(code: int) -> dict[str, str] | None:
    entry = CONNECTION_ERRORS.get(code)
    if entry is None:
        return None
    causa, acao = entry
    return {'causa': causa, 'acao': acao}


def explain(code_or_text: int | str | None) -> dict[str, str] | None:
    """Retorna {'causa': ..., 'acao': ...} para códigos/mensagens conhecidos, ou None."""
    code = find_code(code_or_text)
    return None if code is None else _format_entry(code)


def busy_code(code_or_text: int | str | None) -> int | None:
    """Código da recusa quando ela exige intervalo antes de nova tentativa; senão None."""
    code = find_code(code_or_text)
    return code if code in BUSY_CODES else None


def find_code(code_or_text: int | str | None) -> int | None:
    if code_or_text is None or isinstance(code_or_text, bool):
        return None
    if isinstance(code_or_text, int):
        return code_or_text
    if not isinstance(code_or_text, str):
        return None

    text = code_or_text.strip()
    if not text:
        return None

    hex_match = _HEX_RE.search(text)
    if hex_match:
        return int(hex_match.group(1), 16)

    dec_match = _DEC_UNKNOWN_RE.search(text)
    if dec_match:
        return int(dec_match.group(1), 10)
    if text.isascii() and text.isdigit():
        return int(text, 10)

    short_match = _SHORT_RE.search(text)
    if short_match:
        code = _SHORT_CODES.get(short_match.group(1).upper())
        return code

    lowered = text.lower()
    if 'another remote play session is connected to host' in lowered:
        return 0x80108B10
    if 'remote play versions do not match' in lowered:
        return 0x80108B11
    if 'rp crashed on host' in lowered:
        return 0x80108B15
    if (
        'remote play busy on host' in lowered
        or 'previous session not released' in lowered
        or 'sessão anterior não liberada' in lowered
        or 'sessao anterior nao liberada' in lowered
        or 'não liberou a sessão de uso remoto anterior' in lowered
        or 'nao liberou a sessao de uso remoto anterior' in lowered
        or _BUSY_WORD_RE.search(text)
    ):
        return 0x80108B13

    return None


def enrich_message(message: str) -> str:
    """Acrescenta causa provável e próximo passo à mensagem original, mantendo o código visível."""
    if not message:
        return message
    info = explain(message)
    if info is None:
        return message
    if 'Causa provável:' in message or 'Próximo passo:' in message:
        return message
    return f"{message} — Causa provável: {info['causa']} Próximo passo: {info['acao']}"
