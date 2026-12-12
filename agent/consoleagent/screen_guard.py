"""Classificação experimental por OCR, sem comandos nem gravação de imagens/texto."""
from __future__ import annotations

import re
import unicodedata
import threading
import time

from .vision import normalize, ps4_home_screen

SYSTEM_PHRASES = (
    'conecte um controle sem fio', 'connect a wireless controller',
    'nao e possivel usar esse recurso enquanto outro usuario',
    'quem esta usando este controle', 'selecione um usuario',
    'selecionar usuario', 'selecao de usuario', 'lista de perfis',
    'seja bem vindo ao playstation', 'o aplicativo sera fechado',
    'seja bem vindo de volta ao playstation', 'seja bem vindo ao ps4',
)

# Heuristic locations in the decoded PS5 picture, not desktop/browser regions.
PS5_SPECTATOR_REGIONS = {
    'banner': (.50, .00, 1.00, .30),
    'chat_right': (.50, .20, 1.00, .95),
    'chat_left': (.00, .20, .50, .95),
}
SPECTATOR_OVERLAY_PHRASES = (
    'notificacao', 'notificacoes', 'notification', 'notifications',
    'nova mensagem', 'mensagem recebida', 'new message', 'message received',
    'pressione o botao ps', 'press the ps button', 'bate papo', 'bate-papo',
    'chat', 'party', 'grupo de voz', 'entrou no grupo', 'enviar mensagem', 'send message',
    'centro de controle', 'central de controle', 'control center', 'alternar usuario', 'switch user',
    'trofeu', 'trofeus', 'trophy', 'trophies', 'convite', 'invitation', 'invite',
    'amigo online', 'amigo esta online', 'friend online', 'friend is online',
    'gravacao', 'recording', 'captura', 'screenshot', 'video clip',
    'download', 'atualizacao', 'update', 'bateria', 'battery',
    'id psn', 'psn id', 'online id', 'id online',
)


def spectator_overlay_text(lines):
    if not isinstance(lines,(list,tuple)) or any(not isinstance(line,str) for line in lines):
        raise ValueError('Invalid spectator OCR result')
    text=normalize(' '.join(lines))
    return any(re.search(r'(?<!\w)'+re.escape(phrase)+r'(?!\w)',text)
               for phrase in SPECTATOR_OVERLAY_PHRASES)


def spectator_overlay_verdict(image, ocr):
    """Additional fail-closed cutoff; finite OCR heuristics are not a privacy proof.

    No images/text are recorded. OCR failure or missing pixels cannot authorize.
    Empty banner text is normal, so the independent game/screen gate is required.
    """
    try:
        if image is None or min(image.size)<32:
            return 'DESCONHECIDA'
        width,height=image.size
        for box in PS5_SPECTATOR_REGIONS.values():
            crop=image.crop(tuple(round(n*size) for n,size in zip(box,(width,height,width,height))))
            if spectator_overlay_text(ocr(crop)):
                return 'SOBREPOSICAO_PRIVADA'
        return 'JOGO_ESPERADO'
    except Exception:
        return 'DESCONHECIDA'


class SpectatorScreenGate:
    """Strict spectator sample: no unknown-screen grace, stale means deny.

    This is an additional cutoff, NOT proof that a title-matching frame is safe.
    Production/live media must remain behind the independent review gate.
    """
    def __init__(self, *, clock=time.monotonic, freshness=1.5):
        self.clock, self.freshness = clock, freshness
        self._lock = threading.Lock()
        self._sample = None
        self.epoch = 0

    def observe(self, session, generation, kind):
        with self._lock:
            if kind != 'JOGO_ESPERADO':
                self.epoch += 1
                self._sample = None
            else:
                self._sample = (session, generation, self.clock())

    def allowed(self, session, generation, epoch):
        with self._lock:
            sample = self._sample
            return bool(sample and epoch == self.epoch and sample[:2] == (session, generation)
                        and 0 <= self.clock() - sample[2] <= self.freshness)


def classify_screen(lines: list[str], expected_title: str, *, platform: str = 'PS4') -> str:
    """Assinaturas completas têm precedência sobre o título atrás de um aviso.

    Ausência de título não prova tela de sistema: cutscene/loading são desconhecidos.
    Não usa a busca fuzzy de roteiros (um título parcial não autoriza mídia).
    """
    text = normalize(' '.join(lines))
    normalized = {normalize(line) for line in lines}
    if any(phrase in text for phrase in SYSTEM_PHRASES):
        return 'TELA_DE_SISTEMA'
    if {'controle sem fio', 'ok'} <= normalized:
        return 'TELA_DE_SISTEMA'
    if 'conecte um controle' in text or 'nao e possivel usar esse recurso' in text:
        return 'DESCONHECIDA'  # aviso parcial não confirma o título que aparece atrás
    if normalized & {'menu inicial', 'menu do ps4', 'menu do ps5'}:
        return 'TELA_DE_SISTEMA'
    if ('menu rapido' in normalized and normalized & {'energia', 'fechar aplicativo'}) or (
            {'trofeus', 'configuracoes', 'energia'} <= normalized):
        return 'TELA_DE_SISTEMA'
    # PS5 tem prova espacial própria da home em ps5_screen. A ação "Iniciar"
    # isolada da heurística PS4 também aparece na configuração de um jogo PS5.
    if platform == 'PS4' and any(ps4_home_screen(line, lines) for line in lines):
        return 'TELA_DE_SISTEMA'
    title = normalize(expected_title)
    if title and re.search(r'(?<!\w)' + re.escape(title) + r'(?!\w|\s+\d)', text):
        return 'JOGO_ESPERADO'
    return 'DESCONHECIDA'


def profile_verdict(names: list[str], expected: str, *, unique: bool) -> str:
    """Somente recorte da barra, uma linha, nome exclusivo atestado pela equipe.

    Nunca deduz exclusividade de uma lista parcial de perfis ou de um avatar.
    """
    def exact(s):
        return ' '.join(unicodedata.normalize('NFKC', s).split()).casefold()

    if unique is not True or len(names) != 1 or not exact(expected) or not exact(names[0]):
        return 'inconclusivo'
    if not any(c.isalnum() for c in names[0]) or any(c in names[0] for c in '?\ufffd'):
        return 'inconclusivo'
    return 'confirmado' if exact(names[0]) == exact(expected) else 'divergente'


class ScreenMonitor:
    def __init__(self, expected_title: str, grace: float = 3.0):
        self.expected_title, self.grace = expected_title, grace
        self.missing_since = None
        self.interrupted = False

    def observe(self, lines: list[str], now: float) -> bool:
        if self.interrupted:
            return True
        kind = classify_screen(lines, self.expected_title)
        if kind == 'TELA_DE_SISTEMA':
            self.interrupted = True
        elif kind == 'JOGO_ESPERADO':
            self.missing_since = None
        else:
            if self.missing_since is None:
                self.missing_since = now
            self.interrupted = now - self.missing_since >= self.grace
        return self.interrupted
