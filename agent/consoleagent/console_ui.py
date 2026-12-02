"""Apresentação no terminal para usuários leigos: títulos, estados simples e logs sem traceback."""
from __future__ import annotations

import ctypes
import logging
import sys

WINDOW_TITLE = 'Time de Fora - Agente do console'

_STAGE_MAP: tuple[tuple[tuple[str, ...], str], ...] = (
    (('procur', 'discover', 'busca'), 'Procurando o console na rede...'),
    (('acord', 'wake', 'repouso'), 'Ligando o console em repouso (até 1 min)...'),
    (('conect', 'tentativa', 'pareando', 'pair'), 'Conectando ao console...'),
    (('imagem', 'quadro', 'frame', 'tela'), 'Aguardando a primeira imagem da tela...'),
    (('jogo', 'game', 'roteiro', 'script'), 'Abrindo o jogo no console...'),
    (('encerr', 'desconect', 'stop'), 'Encerrando a conexão anterior...'),
)

_LEVEL_LABELS = {
    logging.DEBUG: 'DETALHE',
    logging.INFO: 'INFO',
    logging.WARNING: 'AVISO',
    logging.ERROR: 'ERRO',
    logging.CRITICAL: 'ERRO',
}


def set_window_title(title: str = WINDOW_TITLE) -> None:
    """Define o título da janela do console no Windows sem falhar em outros ambientes."""
    if sys.platform != 'win32':
        return
    try:
        ctypes.windll.kernel32.SetConsoleTitleW(str(title))
    except Exception:  # noqa: BLE001 - título é apenas visual
        pass


def format_stage(step: str | None) -> str:
    """Converte uma etapa interna em mensagem curta e clara em português."""
    raw = (step or '').strip()
    if not raw:
        return 'Processando etapa...'
    low = raw.lower()
    for keywords, label in _STAGE_MAP:
        if any(k in low for k in keywords):
            return label
    first_line = raw.splitlines()[0].strip()
    return first_line if first_line.endswith(('...', '.', '!', '?')) else f'{first_line}...'


def format_error(reason: str | None) -> str:
    """Traduz falhas comuns para texto simples com próximo passo, sem esconder o erro."""
    raw = (reason or '').strip()
    first_line = raw.splitlines()[0].strip() if raw else ''
    low = raw.lower()

    if any(k in low for k in ('401', '403', 'token', 'não vinculado', 'nao vinculado', 'unauthorized', 'forbidden')):
        return 'Agente não vinculado. No painel, acesse Agentes e dispositivos → Rotacionar tokens e cole em config.json.'
    if any(k in low for k in ('api inacessível', 'api inacessivel', 'connecterror', 'httpx', 'site locaplay')):
        return 'Sem comunicação com o site LocaPlay. Verifique a internet deste PC e o endereço em config.json.'
    if any(k in low for k in ('vigembus', 'vgamepad', 'controle virtual')):
        return 'Driver de controle virtual ausente. Rode instalar.ps1 como administrador, instale o ViGEmBus e reinicie o PC.'
    if any(k in low for k in ('console não encontrado', 'console nao encontrado', 'não respondeu', 'nao respondeu')):
        return 'Console não encontrado na rede. Ligue-o ou ative "Permanecer conectado à Internet" e confira o IP.'
    if any(k in low for k in ('10048', 'address already in use', 'já está em uso', 'ja esta em uso')):
        return 'A porta local do agente já está em uso. Feche outra janela do agente aberta neste PC e tente de novo.'
    if first_line:
        return f'Falha no agente: {first_line}. Veja os detalhes técnicos em logs/agent-tecnico.log.'
    return 'Ocorreu uma falha no agente. Veja os detalhes técnicos em logs/agent-tecnico.log.'


def format_connection_state(state: str, detail: str = '') -> str:
    """Retorna a mensagem de estado de conexão para a janela principal."""
    key = (state or '').strip().lower()
    if key in ('online', 'ready', 'pronto'):
        return 'Conectado ao LocaPlay. Tudo pronto para receber reservas.'
    if key in ('reconnecting', 'reconectando'):
        return 'A conexão com o console caiu. Tentando reconectar automaticamente...'
    if key in ('in_use', 'busy', 'em_uso', 'jogador'):
        return 'Jogador conectado agora. Não feche o programa nem desligue o console.'
    return format_error(detail)


def format_startup_summary(*, heartbeat_ok: bool, error: str | None = None) -> str:
    """Nunca informa 'tudo pronto' se houver erro ou componente desconectado."""
    if error:
        return format_error(error)
    if not heartbeat_ok:
        return 'Sem comunicação com o site LocaPlay. Verifique a internet deste PC e o endereço em config.json.'
    return format_connection_state('online')


class FriendlyConsoleFormatter(logging.Formatter):
    """Formata logs curtos para o terminal, ocultando tracebacks (que ficam só no arquivo)."""

    def __init__(self) -> None:
        super().__init__('%(asctime)s [%(level_label)s] %(message)s', datefmt='%H:%M:%S')

    def format(self, record: logging.LogRecord) -> str:
        copy = logging.makeLogRecord(record.__dict__)
        copy.level_label = _LEVEL_LABELS.get(copy.levelno, copy.levelname)
        has_exc = bool(copy.exc_info or copy.exc_text)
        copy.exc_info = None
        copy.exc_text = None
        copy.stack_info = None
        text = super().format(copy)
        single_line = ' '.join(text.splitlines()).strip()
        if has_exc and 'agent-tecnico.log' not in single_line:
            single_line += ' (detalhes técnicos em logs/agent-tecnico.log)'
        return single_line
