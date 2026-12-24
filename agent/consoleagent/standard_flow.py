"""Abertura padrão do jogo no PS4/PS5, sem roteiro nem imagem: decide o caminho pelo estado do console.

Caminhos (o estado vem da presença PSN e/ou do DDP local, ver presence.py):
1. Console em repouso: a conexão Remote Play acorda (~40 s) e ele para em "Seja bem-vindo" → caminho 2.
2. "Seja bem-vindo… pressione PS" (conta offline na PSN): PS mostra os perfis (último já selecionado) → ✕ → menu
   do console (foco em "Novidades").
3. Menu do console (conta online, sem jogo): → até o ícone do jogo → ✕.
Jogo certo já aberto: só espera ficar pronto. Com OCR, outro aplicativo aberto: PS → menu → Options → fechar →
confirmação lida na tela → presença sem aplicativo; só então procura e abre o jogo desejado.
No menu do PS4 a fila começa em "Store", depois "Novidades"; o 1º ícone à direita de "Novidades" é o último jogo usado
(visto em PS4 real, 28/11/2026). Depois de entrar no perfil o foco já está em "Novidades".
Confirmação: o title ID informado pelo console precisa ser o esperado; ele surge no início do carregamento, então ainda
espera a imagem assentar antes de liberar o jogador.
"""
from __future__ import annotations

import re
import time
import logging
from collections.abc import Callable
from dataclasses import dataclass

from .presence import Presence, StateReader, normalize_title

log = logging.getLogger(__name__)


class FlowError(Exception):
    def __init__(self, message: str, seen: list | None = None):
        super().__init__(message)
        self.seen = seen or []                   # jogos abertos no caminho: [{title_id, title_name}]


class PS5FlowError(FlowError):
    """Diagnóstico controlado: só frases do fluxo e título configurado, sem OCR/perfil."""

    def __init__(self, message: str, image=None):
        super().__init__(message)
        self.image = image  # quadro recusado; persistência depende das regras do trace


def names_match(console_name: str, wanted: str) -> bool:
    """Nome informado pelo console x nome cadastrado (ignora acentos, ®/™, maiúsculas; números precisam bater)."""
    from .vision import contains_text
    return bool(console_name and wanted) and (contains_text(console_name, wanted) or contains_text(wanted, console_name))


HOLD, GAP = 0.2, 0.6     # pela PSN (internet) toques curtos demais se perdem; o "soltar" é reenviado (links.DirectPad.press)


_trace: Callable[[str], None] = lambda label: None


def _tap(pad, name: str, sleep: Callable, gap: float = GAP) -> None:
    pad.press(name, HOLD)
    sleep(gap)
    _trace(name)                                   # diagnóstico: imagem da tela depois de cada toque


@dataclass
class FlowResult:
    title_id: str
    title_name: str
    path: str                  # perfil+menu | menu | já aberto | outro jogo fechado
    tile: int                  # ícone usado (0 = jogo já estava aberto)
    message: str
    seen: list | None = None   # jogos abertos no caminho (reconhecimento)
    confirmation_source: str = ''
    fallback_reason: str = ''


def resume_game(pad, state, frame_ok, expected: str, *, target: str, read_name, read_screen,
                sleep, check, max_tiles=5, settle=2, navigation_budget=lambda minimum: True,
                anchor_snapshot=None) -> bool:
    """Retomada durante sessão: somente menu reconhecido, sem PS/perfil/fechamento.

    Reutiliza nome/ID e reconhecimento do fluxo de preparo. Não executa scripts
    livres do painel durante uma partida. Um único cross no ícone certo; tela
    desconhecida ou diálogo interrompe a navegação, sem tentativas adicionais.
    """
    from .vision import ps4_home_screen
    from .telemetry import resume_skipped

    def skip(reason, focus=''):
        resume_skipped(reason, focus=focus, expected=target)
        return False

    expected = normalize_title(expected)
    check()
    if not expected:
        return skip('sem_codigo')
    if not target or not target.strip():
        return skip('sem_nome')
    if not state.available:
        return skip('presenca_desconhecida')
    focus, lines = anchor_snapshot if anchor_snapshot is not None else (read_name(), read_screen())
    check()
    if not ps4_home_screen(focus, lines, anchor=True):
        return skip('tela_nao_reconhecida', focus)
    previous = None
    for _ in range(max(1, min(15, max_tiles)) + MAX_APPS):
        check()
        p = state.read()
        check()
        # Outra aplicação/perfil ou presença desconhecida: jamais abrir outra.
        if p is None or p.online is None:
            return skip('presenca_desconhecida', focus)
        if p.online is not True:
            return skip('perfil_nao_confirmado', focus)
        if p.title_id and p.title_id != expected:
            return skip('outro_aplicativo', focus)
        focus, lines = read_name(), read_screen()
        check()
        if not ps4_home_screen(focus, lines):
            return skip('tela_nao_reconhecida', focus)
        if previous is not None and focus == previous:
            return skip('foco_parado', focus)  # toque perdido/fim da fila: não insistir
        if names_match(focus, target):
            if not navigation_budget(8):  # toque, confirmação por rede, estabilização e imagem
                return skip('tempo_insuficiente', focus)
            pad.press('cross', HOLD)
            sleep(2)
            # Nunca confirmar um diálogo de fechamento que possa ter surgido.
            p = state.read()
            check()
            if p is None or p.online is None:
                return skip('presenca_desconhecida', focus)
            if p.title_id != expected:
                return skip('abertura_nao_confirmada', focus)
            sleep(settle)
            if not frame_ok():
                return skip('sem_video', focus)
            return True
        if not navigation_budget(15):  # outro ícone ainda exige presença, OCR e confirmação
            return skip('tempo_insuficiente', focus)
        pad.press('dpad_right', HOLD)
        previous = focus
        sleep(1)
    return skip('jogo_nao_encontrado', focus)


def _read(state: StateReader, sleep: Callable, tries: int = 3) -> Presence | None:
    for i in range(tries):
        p = state.read()
        if p is not None:
            return p
        if i < tries - 1:
            sleep(2)
    return None


def _wait_title(state: StateReader, sleep: Callable, clock: Callable, limit: float, ignore: str) -> Presence | None:
    """Espera o console informar um jogo aberto diferente de `ignore` (o que já estava aberto)."""
    deadline = clock() + limit
    while clock() < deadline:
        p = state.read()
        if p is not None and p.title_id and p.title_id != ignore:
            return p
        sleep(2)
    return None


def _menu_anchor(name: str) -> bool:
    return names_match(name, 'PlayStation Store') or names_match(name, 'Novidades') or names_match(name, "What's New")


def open_game(pad, state: StateReader, frame_ok: Callable[[], bool], expected: str = '', *, woke: bool = False,
              detect: bool = False, sleep: Callable = time.sleep, clock: Callable = time.monotonic,
              progress: Callable[[str], None] = lambda s: None, max_tiles: int = 5, settle: float = 8.0,
              expected_name: str = '', start: str = 'auto',
              launch_timeout: float = 25.0, trace: Callable[[str], None] | None = None,
              screen: Callable[[], object] | None = None, read_name: Callable[[], str] | None = None,
              read_screen: Callable[[], list[str]] | None = None,
              title_name: str = '', safe_screen: bool = False,
              verify_profile: Callable[[], bool] | None = None, platform: str = 'PS4',
              app_presence_enabled: bool = False, app_presence=None,
              screen_timeout: float = 120.0, game_references=(),
              can_send_ps_prompt: Callable[[], bool] | None = None,
              can_close_existing: Callable[[], bool] | None = None) -> FlowResult:
    """Abre `expected` (ex.: CUSA05904). No reconhecimento PS4, código informado prevalece
    sobre o nome; sem código, mantém a busca por nome e, sem nome, aceita o 1º jogo."""
    global _trace
    _trace = trace or (lambda label: None)
    supplied_code = expected
    expected = normalize_title(expected)
    if detect and platform == 'PS4' and supplied_code and not expected:
        raise FlowError('Código salvo inválido para reconhecer o jogo no PS4.')
    if not detect and not expected:
        raise FlowError('Código do jogo (CUSA/PPSA) não informado: reconheça o jogo no menu Roteiros.')
    if not state.available and not (platform == 'PS5' and app_presence_enabled):
        raise FlowError('Sem como ler o estado do console (conta PSN não vinculada e console fora da rede local).')

    if platform == 'PS5':
        return _ps5_open(pad, state, frame_ok, expected, expected_name if detect else (title_name or expected_name),
                         screen, sleep, clock, progress, max_tiles, settle, launch_timeout, detect,
                         safe_screen, verify_profile, app_presence_enabled, app_presence,
                         screen_timeout, game_references, can_send_ps_prompt=can_send_ps_prompt,
                         can_close_existing=can_close_existing)

    if safe_screen:
        return _safe_open(pad, state, frame_ok, expected, title_name or expected_name,
                          read_name, read_screen, verify_profile, sleep, clock,
                          max_tiles, settle, launch_timeout, detect)

    progress('lendo o estado do console')
    p = _read(state, sleep)
    path = 'menu'
    # start: 'auto' (pelo estado lido), 'welcome' (usuário diz: repouso/"Seja bem-vindo") ou 'menu' (já no menu do console)
    welcome = start == 'welcome' or (start == 'auto' and (
        (p is not None and p.online is False) or ((p is None or p.online is None) and woke)))
    if welcome and start == 'auto' and read_name and _menu_anchor(read_name() or ''):
        welcome = False
    if start == 'menu' and p is not None and p.online is False and p.source == 'psn':
        raise FlowError(_offline_hint(p))                   # no menu e offline: o perfil em uso é outra conta
    # ------------------------------------------------ "Seja bem-vindo": seleciona o último perfil
    if welcome:
        path = 'perfil+menu'
        for attempt in (1, 2):
            progress(f'selecionando o perfil (tentativa {attempt})')
            _tap(pad, 'ps', sleep, 4)                       # "pressione PS": mostra os perfis
            _tap(pad, 'cross', sleep)
            deadline = clock() + 25
            while clock() < deadline:
                sleep(3)
                p = state.read()
                if p is not None and p.online:
                    break
            if p is not None and p.online:
                break
        if p is not None and p.online is False and p.source == 'psn' and start != 'welcome':
            raise FlowError(_offline_hint(p))
        sleep(3)                                            # menu termina de montar
        p = _read(state, sleep) or p

    current = p.title_id if p else ''
    target = expected_name if detect else (title_name or expected_name)
    if current == expected and (not detect or expected):
        if detect:
            target = p.title_name  # código confirmado: o nome cadastrado pode estar errado
        if read_name:
            focus = read_name() or ''
            if _menu_anchor(focus):
                progress('retomando o jogo aberto pelo menu')
                try:
                    idx, _ = _scan(pad, sleep, read_name, max_tiles, target or p.title_name)
                except NotHome:
                    idx = None
                if not idx:
                    raise FlowError('O jogo está em execução, mas não foi encontrado no menu para retomá-lo.')
                _tap(pad, 'cross', sleep, 2)
            elif target and names_match(focus, target):
                _tap(pad, 'cross', sleep, 2)
        progress('jogo já aberto; conferindo a imagem')
        return _ready(frame_ok, sleep, 3, FlowResult(expected, p.title_name, 'já aberto', 0, 'O jogo já estava aberto.'))

    if detect and expected and (read_name is None or read_screen is None):
        raise FlowError('Reconhecimento por código exige leitura da tela para fechar jogos incorretos.')

    # ------------------------------------------------ menu do console → ícone do jogo
    first = 2 if current else 1             # outro jogo aberto ocupa o 1º ícone (último usado)
    tile, retried, seen = first, False, []
    if current:
        seen.append({'title_id': current, 'title_name': p.title_name if p else ''})
        if detect and not expected and names_match(p.title_name if p else '', expected_name):
            return _ready(frame_ok, sleep, 3, FlowResult(current, p.title_name, 'já aberto', 0, 'O jogo já estava aberto.', seen))

    # A presença pode informar só o nome de um aplicativo (sem CUSA/PPSA).
    # Fechar e confirmar antes da busca evita depender de um segundo cross cego
    # ao abrir outro ícone, quando o diálogo pode ainda nem estar na tela.
    if read_name is not None and read_screen is not None and p and (current or p.title_name):
        _require_closed(pad, state, sleep, clock, read_screen, progress, read_name, seen)
        current, first, tile, path = '', 1, 1, 'outro jogo fechado'

    # ------------------------------------------------ pelo nome do ícone em foco (OCR): só abre o ícone certo
    if read_name is not None:
        if detect and expected:
            r = _detect_ps4_code(pad, state, sleep, clock, read_name, read_screen, progress,
                                 max_tiles, target, expected, path, seen, launch_timeout)
            return _ready(frame_ok, sleep, settle, r)
        r = _by_name(pad, state, sleep, clock, read_name, progress, max_tiles, target, current, detect, expected, path, seen,
                     launch_timeout, read_screen)
        if r is not None:
            if r.title_id and (detect or r.title_id == expected):
                progress('jogo aberto; aguardando carregar')
                return _ready(frame_ok, sleep, settle, r)
            current = r.title_id or current                 # nome bateu mas o código não: segue pela posição
    while tile <= max_tiles:
        if current and read_name is not None and read_screen is not None:
            _require_closed(pad, state, sleep, clock, read_screen, progress, read_name, seen)
            current, path = '', 'outro jogo fechado'
        progress(f'abrindo o jogo pelo menu (ícone {tile})' + (' — nova tentativa' if retried else ''))
        if current or tile > first or path == 'menu' or retried:
            _tap(pad, 'ps', sleep, 3)                       # volta ao menu do console (com ou sem jogo aberto)
        steps = tile                                        # a partir de "Novidades"
        if path != 'perfil+menu' or tile > first or retried:
            for _ in range(6):                              # vai ao início da fila ("Store")
                _tap(pad, 'dpad_left', sleep, 0.45)
            steps = tile + 1                                # Store → Novidades → jogos
        for _ in range(steps):
            _tap(pad, 'dpad_right', sleep)
        before = screen() if screen else None              # menu com o ícone em foco (para saber se algo abriu)
        _tap(pad, 'cross', sleep, 2.0)
        if current:
            _tap(pad, 'cross', sleep)                       # "Fechar o aplicativo atual?" → OK
        progress('aguardando o console abrir o jogo')
        opened = _wait_title(state, sleep, clock, launch_timeout, current)
        if opened is None:
            last = state.read()
            if last is not None and last.online is False and last.source == 'psn':
                raise FlowError(_offline_hint(last), seen)          # sem presença não há como confirmar o jogo
            if _changed(before, screen() if screen else None):
                # Abriu algo que não informa jogo (ex.: app PlayStation Plus, Vídeo): os jogos do menu acabaram.
                _tap(pad, 'ps', sleep, 2)
                progress(f'o ícone {tile} não é um jogo (aplicativo); fim dos jogos do menu')
                break
            if not retried:                                 # toque perdido pela rede: refaz a navegação uma vez
                retried = True
                continue
            raise FlowError(f'O console não informou nenhum jogo aberto em {int(launch_timeout)} s após selecionar o ícone {tile} '
                            '(duas tentativas). Confira a tela do console.', seen)
        retried = False
        seen.append({'title_id': opened.title_id, 'title_name': opened.title_name})
        ok = (names_match(opened.title_name, expected_name) if expected_name else True) if detect and not expected else opened.title_id == expected
        if ok:
            msg = f'{opened.title_name or opened.title_id} ({opened.title_id}) aberto pelo ícone {tile}.'
            result = FlowResult(opened.title_id, opened.title_name, 'outro jogo fechado' if current else path, tile, msg, seen)
            progress('jogo aberto; aguardando carregar')
            return _ready(frame_ok, sleep, settle, result)
        current = opened.title_id                           # abriu outro jogo: tenta o próximo ícone
        tile += 1
    names = ', '.join(f"{s['title_name'] or s['title_id']} ({s['title_id']})" for s in seen) or 'nenhum'
    wanted = expected_name if detect and not expected else expected
    raise FlowError(f'"{wanted}" não estava entre os jogos do menu do console (até {max_tiles} ícones). Jogos abertos: {names}. '
                    'Abra o jogo uma vez no console para ele voltar ao início do menu, ou escolha o jogo certo na lista.', seen)


# Trechos que identificam aplicativos (não jogos) no menu do console — procurados em qualquer parte do nome.
APP_PARTS = ('playstation plus', 'playstation store', 'novidades', 'video', 'share factory', 'sharefactory', 'biblioteca',
             'configurac', 'navegador', 'internet browser', 'spotify', 'youtube', 'netflix', 'twitch', 'media player',
             'amazon', 'disney', 'globoplay', 'crunchyroll', 'hbo', 'playstation now', 'ps now', 'remote play',
             'playstation vr', 'playstation vue', 'playstation app', 'app do ps5', 'ps5 app', 'galeria de captura',
             'reprodutor de midia', 'ao vivo do playstation', 'playstation live', 'live from playstation', 'usb music',
             'musica', 'navegador da internet', 'web browser', 'plex', 'pluto tv', 'deezer', 'apple tv')
APP_WORDS = ('tv', 'ps5', 'vr')


def is_app(name: str) -> bool:
    """Ícone do menu que não é jogo (loja, Novidades, PS Plus, vídeo, streaming…)."""
    from .vision import normalize
    n = normalize(name)
    compact = n.replace(' ', '')
    return (not n or any(part in n or part.replace(' ', '') in compact for part in APP_PARTS)
            or any(word in n.split() for word in APP_WORDS))


MAX_APPS = 10            # aplicativos entre os jogos do menu que podem ser pulados numa varredura


def _ps5_read_screen(screen, sleep, clock, *, on_ps_prompt=None):
    """Aguarda só o toast de conexão: releituras em 2 s, sem tocar no controle."""
    from .vision import focused_name, read_text, ps5_remote_connection_notice, asks_ps_button_lines

    started = clock()
    waiting = False
    while True:
        image = screen()
        focus = focused_name(image, 'PS5') if image is not None else ''
        lines = read_text(image) if image is not None else []
        if on_ps_prompt is not None and asks_ps_button_lines(lines) and on_ps_prompt():
            continue
        if not ps5_remote_connection_notice(focus, lines):
            return image, focus, lines, clock() - started if waiting else 0
        if clock() >= started + 20:
            raise PS5FlowError('PS5: aviso de conexão pelo Uso remoto não desapareceu em 20 s; operação interrompida.', image)
        waiting = True
        sleep(2)


PS5_HOME_HOLD_SECONDS = 1.5


def _ps5_snapshot(screen, sleep, clock, *, on_ps_prompt=None):
    from .vision import ps5_screen
    image = None
    try:
        image, focus, lines, _ = _ps5_read_screen(screen, sleep, clock, on_ps_prompt=on_ps_prompt)
        if image is not None:
            return ps5_screen(image, focus, lines), focus, image
    except FlowError:
        raise
    except Exception:
        pass
    raise PS5FlowError('PS5: tela inicial de Jogos e foco não reconhecidos.', image)


def _ps5_home(screen, sleep, clock, *, on_ps_prompt=None):
    kind, focus, image = _ps5_snapshot(screen, sleep, clock, on_ps_prompt=on_ps_prompt)
    if kind != 'home':
        raise PS5FlowError(f"PS5: não foi possível confirmar a tela inicial de Jogos. "
                           f"Nenhum jogo foi aberto nesta etapa. Deixe o console na aba Jogos e tente novamente "
                           f"(tipo={kind}, foco lido={str(focus or '')[:40]!r}).", image)
    return focus


PS5_HOME_WAIT_SECONDS = 10.0


def _ps5_wait_home_after_ps(pad, screen, sleep, clock, *, wait=PS5_HOME_WAIT_SECONDS):
    """Depois do PS longo, espera a tela inicial (o jogo pode demorar a sair pela PSN).

    Somente lê a tela. Se a Central de Controle abriu (PS lido como toque curto),
    envia um único Círculo para fechá-la. Nunca repete o PS nem aperta outro botão.
    """
    sleep(2)
    deadline = clock() + wait
    closed_control = False
    while True:
        try:
            kind, focus, image = _ps5_snapshot(screen, sleep, clock)
        except PS5FlowError as error:
            if 'Uso remoto' in str(error):
                raise          # aviso de conexão persistente: mesma recusa do restante do fluxo
            kind, focus = 'unreadable', ''
        if kind == 'home' and focus:
            return focus
        if kind == 'control' and not closed_control:
            closed_control = True
            _tap(pad, 'circle', sleep, 1)
            continue
        last = f"tipo={kind}, foco={str(focus or '')[:40]!r}"
        if clock() >= deadline:
            raise PS5FlowError(f'PS5: tela inicial de Jogos e foco não reconhecidos ({last}).')
        sleep(1)


def close_ps5_game(pad, app, target, screen, *, sleep=time.sleep, clock=time.monotonic,
                   timeout=25.0):
    """PS longo → home/jogo confirmado → Options → seleção lida → X.

    O término só é confirmado por home e presença online sem aplicativo.
    Uma leitura ausente/offline jamais é evidência de encerramento.
    """
    from .vision import ps5_title_matches, ps5_close_focused
    if not target or is_app(target):
        raise PS5FlowError('PS5: jogo a fechar não identificado.')
    _ps5_read_screen(screen, sleep, clock)
    pad.press('ps', PS5_HOME_HOLD_SECONDS)
    focus = _ps5_wait_home_after_ps(pad, screen, sleep, clock)
    if not ps5_title_matches(focus, target):
        raise PS5FlowError('PS5: foco não corresponde ao jogo a fechar; Options não enviado.')
    _tap(pad, 'options', sleep, 1)
    try:
        image, _, _, _ = _ps5_read_screen(screen, sleep, clock)
        selected = ps5_close_focused(image)
    except FlowError:
        raise
    except Exception:
        selected = False
    if not selected:
        _tap(pad, 'circle', sleep)
        raise PS5FlowError('PS5: foco em Fechar jogo não comprovado; menu cancelado sem X.')
    _tap(pad, 'cross', sleep, 2)
    deadline = clock() + timeout
    while clock() <= deadline:
        p = _app_read(app)
        if p and p.online is True and not p.title_id and not p.title_name:
            kind, focus, _ = _ps5_snapshot(screen, sleep, clock)
            if kind == 'home' and ps5_title_matches(focus, target):
                return
        sleep(2)
    raise PS5FlowError('PS5: presença PS App não confirmou o fechamento do jogo.')


def _ps5_detect_code(pad, app, expected, target, screen, frame_ok, sleep, clock,
                     progress, max_tiles, launch_timeout, screen_timeout, settle, references,
                     *, on_ps_prompt=None, can_close_existing=None):
    from .vision import normalize, ps5_title_matches
    seen = []
    limit = max(1, min(15, max_tiles))
    steps = limit + MAX_APPS

    def require_authorization():
        if can_close_existing is None or not can_close_existing():
            raise PS5FlowError(
                'PS5: reconhecimento por código não autorizado. '
                'É necessário Reconhecer jogo, sem sessão ativa, ativação ou reconexão.')

    # A busca abre e fecha candidatos. Revalidar também a navegação e o PS
    # impede continuar enviando comandos se uma sessão começar durante a busca.
    original_pad = pad

    class RecognitionPad:
        def press(self, button, hold):
            require_authorization()
            original_pad.press(button, hold)

    pad = RecognitionPad()
    original_ps_prompt = on_ps_prompt
    if original_ps_prompt is not None:
        def on_ps_prompt():
            require_authorization()
            return original_ps_prompt()

    def anchor():
        focus = _ps5_home(screen, sleep, clock, on_ps_prompt=on_ps_prompt)
        repeats = 0
        for _ in range(steps):
            previous = normalize(focus)
            _tap(pad, 'dpad_left', sleep)
            focus = _ps5_home(screen, sleep, clock, on_ps_prompt=on_ps_prompt)
            repeats = repeats + 1 if normalize(focus) == previous else 0
            if repeats >= 2:
                if normalize(focus) in {'playstation plus', 'playstation store', 'ps plus', 'ps store', 'store'}:
                    return
                break
        raise PS5FlowError('PS5: começo da fileira não confirmado.')

    def blocked(name):
        return is_app(name) or normalize(name) in {
            'store', 'ps store', 'ps plus', 'boas vindas', 'welcome', 'welcome hub',
            'galeria de midia', 'media gallery', 'game library', 'explorar', 'explore',
            'jogos', 'games', 'midia', 'media', 'game base',
        }

    def empty_presence():
        p = _app_read(app)
        if p is None or p.online is not True:
            raise PS5FlowError('PS5: presença PS App indisponível para reconhecer por código.')
        return p

    try:
        require_authorization()
        before = empty_presence()
        if before.title_id or before.title_name:
            close_ps5_game(pad, app, before.title_name, screen, sleep=sleep, clock=clock, timeout=launch_timeout)
        kind, _, _ = _ps5_snapshot(screen, sleep, clock, on_ps_prompt=on_ps_prompt)
        if kind == 'control':
            _tap(pad, 'circle', sleep, 1)
        anchor()
        candidates, visited = [], set()
        for _ in range(steps):
            focus = _ps5_home(screen, sleep, clock, on_ps_prompt=on_ps_prompt)
            name = normalize(focus)
            if name in visited:
                break
            visited.add(name)
            if not blocked(focus):
                candidates.append(focus)
                if len(candidates) >= limit:
                    break
            _tap(pad, 'dpad_right', sleep)
        candidates.sort(key=lambda name: (not ps5_title_matches(name, target), not names_match(name, target)))
        for tile, candidate in enumerate(candidates, 1):
            anchor()
            for _ in range(steps):
                if ps5_title_matches(_ps5_home(screen, sleep, clock, on_ps_prompt=on_ps_prompt), candidate):
                    break
                _tap(pad, 'dpad_right', sleep)
            else:
                raise PS5FlowError('PS5: jogo saiu da fileira durante o reconhecimento.')
            before = empty_presence()
            if before.title_id or before.title_name:
                raise PS5FlowError('PS5: aplicativo aberto antes do reconhecimento; busca interrompida.')
            if not ps5_title_matches(_ps5_home(screen, sleep, clock, on_ps_prompt=on_ps_prompt), candidate) or blocked(candidate):
                raise PS5FlowError('PS5: foco mudou antes da abertura por código.')
            progress(f'reconhecendo jogo pelo código (ícone {tile})')
            _tap(pad, 'cross', sleep, 2)
            deadline = clock() + launch_timeout
            opened = None
            while clock() < deadline:
                p = empty_presence()
                if p.title_id and p.title_name:
                    opened = p
                    break
                sleep(2)
            if opened is None:
                raise PS5FlowError('PS5: PS App não informou o código do jogo; nenhum outro X enviado.')
            seen.append({'title_id': opened.title_id, 'title_name': opened.title_name})
            if opened.title_id == expected:
                result = _ps5_confirm(pad, app, before, frame_ok, expected, opened.title_name, screen,
                                      sleep, clock, progress, tile, settle, launch_timeout,
                                      screen_timeout, False, references, on_ps_prompt=on_ps_prompt)
                result.seen = seen
                return result
            close_ps5_game(pad, app, opened.title_name, screen, sleep=sleep, clock=clock, timeout=launch_timeout)
        raise PS5FlowError(f'PS5: código {expected} ausente entre os jogos da fileira (até {limit} jogos).')
    except FlowError as error:
        error.seen = seen
        raise


def _ps5_open(pad, state, frame_ok, expected, target, screen, sleep, clock, progress,
              max_tiles, settle, launch_timeout, detect, safe_screen, verify_profile,
              app_presence_enabled=False, app_presence=None, screen_timeout=120.0, game_references=(),
              *, can_send_ps_prompt=None, can_close_existing=None):
    """PS5: círculo fecha Central; fileira reconhecida, título inteiro e um único X.

    Nunca usa o PS curto/âncora Novidades/fallback por posição do PS4. Jogo,
    perfil ou diálogo desconhecido exige voltar manualmente à tela inicial.
    """
    from .vision import (ps5_screen, ps5_title_matches, normalize, PS5_HOME_BLOCKED, ps5_mask_narrative_words,
                         PS5_ROW_END_APPS)
    from .screen_guard import classify_screen

    def blocked(name):
        return is_app(name) or normalize(name) in PS5_ROW_END_APPS or normalize(name) in {
            'store', 'ps store', 'ps plus', 'boas vindas', 'welcome', 'welcome hub',
        }

    if screen is None or not target or blocked(target):
        raise PS5FlowError('PS5: informe o nome do jogo e disponibilize a leitura da tela inicial.')
    if safe_screen and (detect or verify_profile is None):
        raise PS5FlowError('Inconclusivo: confirme o perfil exclusivo antes de abrir o jogo no PS5.')

    ps_prompt_sent = [False]

    def on_ps_prompt() -> bool:
        if ps_prompt_sent[0] or can_send_ps_prompt is None or not can_send_ps_prompt():
            return False
        ps_prompt_sent[0] = True
        pad.press('ps', HOLD)
        sleep(1.5)
        _trace('ps')
        return True

    if detect and expected and app_presence_enabled:
        return _ps5_detect_code(pad, app_presence, expected, target, screen, frame_ok, sleep, clock,
                                progress, max_tiles, launch_timeout, screen_timeout, settle, game_references,
                                on_ps_prompt=on_ps_prompt, can_close_existing=can_close_existing)

    # detect também indica by_name no preparo de reservas. O fechamento novo
    # exige autorização explícita do reconhecimento administrativo sem jogador.
    if detect and app_presence_enabled and can_close_existing is not None and can_close_existing():
        before = _app_read(app_presence)
        if before is not None and (before.title_id or before.title_name):
            progress('fechando o jogo aberto antes de reconhecer no PS5')
            log.info('ps5_reconhecimento fechando aplicativo anterior')

            class RecognitionPad:
                def press(self, button, hold):
                    if not can_close_existing():
                        raise PS5FlowError('PS5: autorização para fechar o aplicativo revogada.')
                    pad.press(button, hold)

            try:
                close_ps5_game(RecognitionPad(), app_presence, before.title_name, screen,
                               sleep=sleep, clock=clock, timeout=launch_timeout)
            except FlowError as error:
                log.warning('ps5_reconhecimento fechamento anterior não confirmado')
                raise PS5FlowError(
                    'PS5: não foi possível fechar o jogo aberto antes de reconhecer. '
                    'Feche o aplicativo no console e tente reconhecer novamente.',
                    getattr(error, 'image', None)) from error

    def snapshot():
        image = None
        try:
            image, focus, lines, _ = _ps5_read_screen(screen, sleep, clock, on_ps_prompt=on_ps_prompt)
            if image is None:
                raise PS5FlowError('PS5: tela não reconhecida; sem imagem do console.')
            kind = ps5_screen(image, focus, lines)
        except FlowError:
            raise
        except Exception as error:
            raise PS5FlowError('PS5: tela não reconhecida; leitura de imagem/OCR indisponível.', image) from error
        if kind == 'other':
            raise PS5FlowError('PS5: tela não reconhecida (jogo/outra tela); volte à tela inicial de Jogos.', image)
        if safe_screen and not verify_profile():
            raise PS5FlowError('Inconclusivo: perfil exclusivo não confirmado no PS5.')
        return kind, focus, image

    def home():
        kind, focus, image = snapshot()
        if kind != 'home':
            raise PS5FlowError('PS5: tela inicial não reconhecida; navegação interrompida.', image)
        return focus

    def launched():
        # A presença pode continuar informando o jogo enquanto o menu/aviso
        # está aberto. Exigir saída da fileira/Central, sem confirmação de aviso.
        try:
            image, focus, lines, _ = _ps5_read_screen(screen, sleep, clock, on_ps_prompt=on_ps_prompt)
            if image is None:
                return False
            if ps5_screen(image, focus, lines) != 'other':
                return False
            if any(word in normalize(' '.join(ps5_mask_narrative_words(lines))) for word in PS5_HOME_BLOCKED):
                return False
            kind = classify_screen(lines, target)
            return kind == 'JOGO_ESPERADO' if safe_screen else kind != 'TELA_DE_SISTEMA'
        except FlowError:
            raise
        except Exception:
            return False

    kind, focus, image = snapshot()
    if kind == 'control':
        progress('fechando a Central de Controle do PS5')
        _tap(pad, 'circle', sleep, 1)
        focus = home()
    progress('indo ao começo da fileira do PS5')
    limit = max(1, min(15, max_tiles)) + MAX_APPS
    # Repetição só vale na âncora conhecida (Plus/Store). Título de jogo
    # repetido pode ser comando perdido e nunca prova o começo da fileira.
    repeats = 0
    for _ in range(limit):
        previous = normalize(focus)
        _tap(pad, 'dpad_left', sleep)
        focus = home()
        repeats = repeats + 1 if normalize(focus) == previous else 0
        if repeats >= 2:
            if normalize(focus) not in {'playstation plus', 'playstation store', 'ps plus', 'ps store', 'store'}:
                raise PS5FlowError('PS5: foco parado fora do começo conhecido da fileira.')
            break
    else:
        raise PS5FlowError('PS5: não foi possível confirmar o começo da fileira.')

    progress('procurando o título na fileira do PS5')
    seen_names = set()
    # Sem código (reconhecimento/abertura por nome) o catálogo pode trazer a edição
    # que o console não mostra. Só o sufixo conhecido sai; a igualdade segue exata.
    names = [target]
    if detect and not expected:
        base = re.sub(r'\s*[-:–—]?\s*\b(?:deluxe|ultimate|gold)\s+edition\s*$', '', target, flags=re.IGNORECASE)
        if base and base != target and not blocked(base):
            names.append(base)
    for tile in range(limit):
        focus = home()  # releitura do mesmo quadro para classificação e título
        name = normalize(focus)
        if name in seen_names:
            break
        seen_names.add(name)
        match = next((wanted for wanted in names if ps5_title_matches(focus, wanted)), None)
        if not blocked(focus) and match:
            target = match  # o resto da abertura confirma o nome que o console mostra
            p = _app_read(app_presence) if app_presence_enabled else _read(state, sleep)
            guarded_presence = _read(state, sleep) if safe_screen and app_presence_enabled else p
            if (not app_presence_enabled or safe_screen) and (guarded_presence is None or guarded_presence.online is not True):
                raise PS5FlowError('PS5: presença do perfil indisponível; abertura interrompida.')
            if safe_screen and (guarded_presence.title_id or guarded_presence.title_name
                                or (p is not None and (p.title_id or p.title_name))):
                raise PS5FlowError('Inconclusivo: aplicativo aberto durante o preparo seguro do PS5.')
            # A leitura de presença pode demorar: revalidar a tela imediatamente
            # antes do único X. Nenhum diálogo recebe confirmação automática.
            if not ps5_title_matches(home(), target):
                raise PS5FlowError('PS5: foco mudou antes da abertura; título não confirmado.')
            _tap(pad, 'cross', sleep, 2)
            if app_presence_enabled:
                return _ps5_confirm(pad, app_presence, p, frame_ok, expected, target, screen,
                                    sleep, clock, progress, tile, settle, launch_timeout,
                                    screen_timeout, detect, game_references, safe_screen, verify_profile,
                                    on_ps_prompt=on_ps_prompt)
            deadline = clock() + launch_timeout
            while clock() < deadline:
                p = state.read()
                if p and p.title_id:
                    correct = (bool(normalize_title(p.title_id)) and ps5_title_matches(p.title_name, target)
                               if detect else p.title_id == expected)
                    if correct and launched():
                        seen = [{'title_id': p.title_id, 'title_name': p.title_name}]
                        result = FlowResult(p.title_id, p.title_name, 'menu PS5', tile,
                                            f'{p.title_name or target} ({p.title_id}) aberto pelo título no PS5.', seen)
                        result = _ready(frame_ok, sleep, settle, result)
                        if not launched():
                            raise PS5FlowError('PS5: abertura não confirmada após o carregamento.')
                        return result
                sleep(2)
            raise PS5FlowError('PS5: abertura não confirmada pelo console; nenhum outro X foi enviado.')
        _tap(pad, 'dpad_right', sleep)
    raise PS5FlowError(f'PS5: jogo "{target}" não encontrado na fileira da tela inicial (até {limit} itens).')


def _app_read(app):
    # Nunca propagar resposta/exceção de rede ou dados da conta para o job/log.
    try:
        p = app.read() if app is not None else None
        if (isinstance(p, Presence) and type(p.online) is bool
                and isinstance(p.title_id, str) and isinstance(p.title_name, str)
                and (not p.title_id or normalize_title(p.title_id) == p.title_id)):
            return p
    except Exception:
        pass
    return None


_PS5_GAME_MENUS = (
    ('mapa', {'legenda', 'marcador', 'viagem rapida', 'zoom', 'remover destino'}),
    ('pausa', {'continuar', 'retomar', 'reiniciar checkpoint'}),
    ('loja', {'comprar', 'vender', 'equipamentos', 'itens'}),
    ('map', {'legend', 'marker', 'fast travel', 'zoom'}),
    ('paused', {'resume', 'continue', 'restart checkpoint'}),
    ('shop', {'buy', 'sell', 'equipment', 'items'}),
)


def _ps5_map_circle_exit(image, labels):
    """Reconhece a legenda específica da captura do mapa, sem presumir que @ é círculo."""
    if not {'mapa', 'registro', 'progresso', 'remover destino'} <= labels:
        return False
    if 'sair' not in labels:
        return False
    from pathlib import Path
    import numpy as np
    from PIL import Image
    reference = np.asarray(Image.open(Path(__file__).with_name('card364_circle.png')).convert('L'), dtype='float32')
    frame = image.convert('L').resize((1280, 720))
    actual = np.asarray(frame.crop((1232, 680, 1258, 705)), dtype='float32')
    reference -= reference.mean()
    actual -= actual.mean()
    denom = float(np.linalg.norm(reference) * np.linalg.norm(actual))
    return denom > 0 and float((reference * actual).sum() / denom) >= 0.94


def ps5_cloud_observation(app, expected, target, screen, frame_ok, *, safe_screen=False,
                          verify_profile=None, require_name=False, diagnostic=None, game_menu=None):
    """Confirma presença e tela ou reporta um menu de jogo para recuperação."""
    from .vision import (focused_name, read_text, ps5_screen, normalize,
                         PS5_HOME_BLOCKED, ps5_cloud_without_connection_notice, ps5_mask_narrative_words)
    from .screen_guard import SYSTEM_PHRASES, classify_screen

    def reject(reason, image=None, rule=None):
        # `rule` é um termo das nossas listas, nunca o texto lido na tela.
        if rule:
            log.info('ps5_cloud_observacao motivo=%s regra=%s', reason, rule)
        else:
            log.info('ps5_cloud_observacao motivo=%s', reason)
        if diagnostic is not None:
            import inspect
            params = inspect.signature(diagnostic).parameters.values()
            accepts_rule = (len(params) >= 3 or any(
                p.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD) for p in params))
            diagnostic(reason, image, rule) if accepts_rule else diagnostic(reason, image)
        return None

    p = _app_read(app)
    if p is None:
        return reject('presenca')
    if p.online is not True:
        return reject('offline')
    if p.title_id and p.title_id != expected:
        # O coordenador zera a sequência e só declara divergência ao fim do prazo.
        reject('titulo_divergente')
        return p
    if p.title_id != expected:
        return reject('presenca')
    if require_name and not p.title_name:
        return reject('sem_nome')  # Reconhecer não inventa nome a partir do cadastro.
    image = None
    stage = 'frame'
    try:
        image = screen()
        if image is None or not frame_ok():
            return reject('frame', image)
        focus, lines = focused_name(image, 'PS5'), read_text(image)
        observation_lines = ps5_cloud_without_connection_notice(lines)
        has_notice = observation_lines != lines
        unmasked_text = normalize(' '.join(observation_lines))
        labels = {normalize(line) for line in observation_lines}
        menu = next((header for header, markers in _PS5_GAME_MENUS
                     if header in labels and markers & labels), None)
        circle_back = any(re.fullmatch(r'\s*(?:[○◯⭕]|círculo|circle)\s*[:–-]?\s*(?:voltar|back)\s*',
                                      line, re.IGNORECASE) for line in observation_lines)
        if menu == 'mapa' and not circle_back:
            circle_back = _ps5_map_circle_exit(image, labels)
        observation_lines = ps5_mask_narrative_words(observation_lines)
        text = normalize(' '.join(observation_lines))
        if (ps5_screen(image, focus, lines) != 'other'
                or (has_notice and ps5_screen(image, focus, observation_lines) != 'other')
                or (menu and labels & {'sair', 'exit'} and ps5_screen(
                    image, focus, [line for line in observation_lines
                                   if normalize(line) not in {'sair', 'exit'}]) != 'other')):
            return reject('tela_home', image)
        explicit_blocks = (
            'licenca', 'licencas', 'license', 'licenses',
            'playstation store', 'biblioteca', 'game library',
            'selecionar perfil', 'switch user',
            # Falha de aplicativo do PS5 (BUG-0095): vale também com o aviso na tela.
            'erro no seguinte aplicativo', 'algo deu errado com este jogo',
            'something went wrong with this game', 'algo deu errado com este aplicativo', 'erro no software do sistema',
        )
        # BUG-0095: erro do próprio jogo não bloqueia; código de erro do PS5 sim.
        ps_error = re.search(r'(?<!\w)(?:ce|ws|np|su|nw|wv) \d{5,}', text)
        if ps_error:
            return reject('palavra_bloqueada', image, 'codigo de erro do console')
        # A máscara de palavras narrativas não pode apagar 'erro' de uma frase de falha do próprio PS5.
        app_failure = next((phrase for phrase in explicit_blocks[-5:] if phrase in unmasked_text), None)
        if app_failure:
            return reject('palavra_bloqueada', image, app_failure)
        if has_notice:
            game_words = {'erro', 'error'}
            rule = next((word for word in (*PS5_HOME_BLOCKED, *explicit_blocks)
                         if word not in game_words and word in text), None)
            if rule is None and classify_screen(observation_lines, target, platform='PS5') == 'TELA_DE_SISTEMA':
                rule = 'tela de sistema'
            if rule:
                return reject('palavra_bloqueada', image, rule)
        else:
            # Com o título confirmado pela PSN, bloqueia telas/diálogos de sistema
            # por frase inteira ou conjunto (verbo + jogo/botões, erro + botões, licença),
            # não palavras comuns isoladas de menu do jogo.
            system_phrases = (
                'selecionar usuario', 'selecao de usuario', 'selecione um usuario',
                'quem esta usando este controle', 'switch user', 'selecionar perfil', 'log out',
                'seja bem vindo', 'welcome', 'sera fechado', 'will be closed',
                'conecte um controle', 'controle sem fio', 'connect a wireless controller',
                'nao e possivel usar esse recurso', 'uso remoto',
                'centro de controle', 'central de controle', 'control center',
                'desligar', 'turn off', 'modo de repouso',
                'licenca', 'licencas', 'license', 'licenses',
                'verificar a licenca', 'restaurar licencas', 'restore licenses',
                'nao foi possivel usar o conteudo', 'cannot use the content',
                'playstation store', 'biblioteca', 'game library',
                'erro no seguinte aplicativo', 'algo deu errado com este jogo',
                'something went wrong with this game', 'algo deu errado com este aplicativo', 'erro no software do sistema',
                'fechar jogo', 'fechar o jogo', 'fechar aplicativo', 'fechar o aplicativo',
                'close game', 'close the game', 'close application', 'close the application',
                'sair do jogo', 'sair deste jogo', 'exit game', 'exit the game',
                'quit game', 'quit the game',
                'excluir jogo', 'excluir o jogo', 'delete game', 'delete the game',
                # Telas de sistema apontadas na revisão: dados salvos, listas e grupos.
                'dados salvos', 'dados guardados', 'saved data', 'excluir tudo', 'delete all',
                'excluindo', 'deleting', 'data deleted', 'application closed', 'aplicativo foi fechado',
                'sair da party', 'sair do grupo', 'leave party',
                'nao e possivel usar o conteudo', 'logout', 'fazer logout',
                'trocar de usuario', 'adicionar usuario', 'add user', 'sair da conta', 'sign out',
                'confirmar compra', 'confirm purchase', 'finalizar compra', 'saldo da carteira',
                'wallet balance', 'adicionar fundos', 'add funds',
                'software do sistema', 'system software', 'data e hora', 'date and time',
                'economia de energia', 'power saving',
            )
            system_elements = (
                set(SYSTEM_PHRASES) | set(PS5_HOME_BLOCKED) | set(system_phrases)
                | {'ok', 'energia', 'menu inicial', 'menu do ps4', 'menu do ps5',
                   'menu rapido', 'trofeus', 'jogos', 'midia',
                   'games', 'media', 'uso remoto conectado'}
            )
            raw_text = text
            psn_title = normalize(p.title_name)
            discounted_title = False
            # Não desconta quando o nome é parte de uma frase de sistema presente na tela
            # (ex.: jogo "Control" e "Control Center").
            part_of_system = any(
                phrase != psn_title
                and re.search(r'(?<!\w)' + re.escape(psn_title) + r'(?!\w)', phrase)
                and re.search(r'(?<!\w)' + re.escape(phrase) + r'(?!\w)', text)
                for phrase in system_phrases)
            if psn_title and psn_title not in system_elements and not part_of_system:
                new_text, count = re.subn(
                    r'(?<!\w)' + re.escape(psn_title) + r'(?!\w)', ' ', text, count=1)
                if count:
                    discounted_title = True
                    text = ' '.join(new_text.split())
            if not discounted_title:
                target_norm = normalize(target)
                if target_norm and target_norm not in system_elements:
                    discounted_title = bool(re.search(
                        r'(?<!\w)' + re.escape(target_norm) + r'(?!\w)', raw_text))

            def has_phrase(phrase: str) -> bool:
                return bool(re.search(r'(?<!\w)' + re.escape(phrase) + r'(?!\w)', text))

            dialog_verbs = ('fechar', 'close', 'excluir', 'delete', 'sair', 'exit', 'quit')
            dialog_buttons = ('ok', 'cancelar', 'cancel', 'confirmar', 'confirm', 'sim', 'yes', 'nao', 'no')
            has_verbs = any(has_phrase(v) for v in dialog_verbs)
            non_label_text = normalize(' '.join(
                line for line in observation_lines if normalize(line) not in {'sair', 'exit'}))
            other_verb = any(re.search(r'(?<!\w)' + re.escape(v) + r'(?!\w)', non_label_text)
                             for v in dialog_verbs)
            title_dialog = discounted_title and (not menu or other_verb)
            has_dialog = has_verbs and (title_dialog or any(has_phrase(b) for b in dialog_buttons))

            # Aplicativo ou lista do console junto de verbo de saída/exclusão.
            has_system_list = any(has_phrase(v) for v in dialog_verbs) and any(
                has_phrase(a) for a in ('notificacoes', 'notifications', 'youtube', 'netflix', 'party'))

            rule = next((phrase for phrase in system_phrases if has_phrase(phrase)), None)
            if rule is None and has_system_list:
                rule = 'lista do console'
            if rule is None and has_dialog:
                rule = 'dialogo de fechar, excluir ou sair'
            if rule is None and classify_screen(observation_lines, target, platform='PS5') == 'TELA_DE_SISTEMA':
                rule = 'tela de sistema'
            if rule:
                return reject('palavra_bloqueada', image, rule)
        # Mesma prova de perfil do preparo protegido, conferida DEPOIS da abertura.
        stage = 'perfil'
        if safe_screen and (verify_profile is None or not verify_profile()):
            return reject('perfil', image)
    except Exception:
        # Falha de OCR/frame não é prova de jogo e não sai como diagnóstico bruto.
        return reject(stage, image)
    if menu:
        reject('menu_de_jogo', image, menu)
        if game_menu is not None and not has_notice:
            game_menu(menu, circle_back)
        return None
    return p


def _ps5_confirm(pad, app, before, frame_ok, expected, target, screen, sleep, clock,
                 progress, tile, settle, app_timeout, screen_timeout, detect, references,
                 safe_screen=False, verify_profile=None, *, on_ps_prompt=None):
    from .vision import (ps5_screen, normalize, PS5_HOME_BLOCKED, ps5_mask_narrative_words,
                         ps5_game_title_matches, match_score, MATCH_THRESHOLD)
    from .screen_guard import classify_screen
    from PIL import ImageStat

    reason = ('app_unavailable' if before is None else 'app_preexisting_title'
              if before.title_id or before.title_name else 'app_offline' if not before.online else '')
    if reason == 'app_preexisting_title':
        progress('conta pode estar em uso em outro console')
        log.warning('PS5: conta pode estar em uso em outro console')
    deadline = clock() + app_timeout
    stable_since = None
    app_confirmed = False
    consecutive = 0
    skipped = False
    fallback_logged = False
    last_image = None

    def fail(message, image=None):
        if detect and reason and 'código manualmente' not in message:
            message += ' Informe o código manualmente; a tela não fornece title_id.'
        error = PS5FlowError(message, image)
        error.confirmation_source = 'tela' if reason else 'psn'
        error.fallback_reason = reason
        log.info('ps5_confirmacao_falhou fonte=%s motivo_b=%s', error.confirmation_source, reason or 'nenhum')
        raise error

    while True:
        if not reason:
            p = _app_read(app)
            if p is None:
                reason = 'app_unavailable'
            elif not p.online:
                reason = 'app_offline'
            elif p.title_id or p.title_name:
                correct = (bool(p.title_id) and ps5_game_title_matches([p.title_name], target)
                           if detect else p.title_id == expected)
                if not correct:
                    fail('PS5: PS App informa outro jogo; abertura não confirmada.')
                if not app_confirmed:
                    # O prazo de A cobre apenas a chegada do título. Inclusive
                    # no último poll, a tela ganha seu próprio prazo completo.
                    app_confirmed = True
                    deadline = clock() + screen_timeout
            elif not app_confirmed and clock() >= deadline:
                reason = 'app_no_title'
        if reason and not fallback_logged:
            deadline = clock() + screen_timeout
            fallback_logged = True
            consecutive, stable_since = 0, None
            log.info('ps5_confirmacao fonte=tela motivo_b=%s', reason)
            progress(f'confirmando o jogo pela tela ({reason})')
        if clock() >= deadline:
            fail('PS5: abertura não confirmada; prazo de confirmação esgotado.', last_image)
        try:
            image, focus, lines, waited = _ps5_read_screen(screen, sleep, clock, on_ps_prompt=on_ps_prompt)
            deadline += waited
            last_image = image
            text = normalize(' '.join(ps5_mask_narrative_words(lines)))
            clean = (image is not None and frame_ok()
                     and ps5_screen(image, focus, lines) == 'other'
                     and not any(word in text for word in PS5_HOME_BLOCKED)
                     and classify_screen(lines, target) != 'TELA_DE_SISTEMA'
                     and not any(word in text for word in ('conecte um controle', 'nao e possivel usar esse recurso')))
            if safe_screen:
                clean = (clean and classify_screen(lines, target) == 'JOGO_ESPERADO'
                         and verify_profile is not None and verify_profile())
            if reason and clean:
                clean = ImageStat.Stat(image.convert('L').resize((160, 90))).mean[0] > 8
            if reason and clean and not skipped and 'sony interactive entertainment' in text:
                skipped = True
                _tap(pad, 'circle', sleep)
                consecutive, stable_since = 0, None
                continue
            positive = (ps5_game_title_matches(lines, target) or
                        any(match_score(image, ref) >= MATCH_THRESHOLD for ref in references)) if reason and clean else False
            confirmed = positive if reason else bool(p and p.title_id and (
                ps5_game_title_matches([p.title_name], target) if detect else p.title_id == expected))
            if clean and confirmed:
                consecutive += 1
                if stable_since is None:
                    stable_since = clock()
                # Estabilidade da evidência, não dos pixels: vídeos e menus
                # animados são válidos. Cada leitura fica separada por 2 s.
                if consecutive >= 2 and clock() - stable_since >= max(2, settle):
                    source = 'tela' if reason else 'psn'
                    log.info('ps5_confirmacao fonte=%s motivo_b=%s', source, reason or 'nenhum')
                    if reason and detect:
                        fail('PS5: jogo visto na tela. Informe o código manualmente; a tela não fornece title_id.', image)
                    code = expected if reason or not detect else p.title_id
                    return FlowResult(code, target, 'menu PS5', tile,
                                      f'{target} ({code}) confirmado por {source}.',
                                      [{'title_id': code, 'title_name': target}], source, reason)
            else:
                consecutive, stable_since = 0, None
        except FlowError:
            raise
        except Exception:
            consecutive, stable_since = 0, None
        sleep(2)


class NotHome(Exception):
    pass


def _to_store(pad, sleep, read_name, attempts: int = 3) -> bool:
    """Garante o menu do console: vai ao início da fila e confere que o foco está em "PlayStation Store".
    Em outra tela (app aberto, catálogo do PS Plus…) aperta PS e tenta de novo. False = OCR não leu nada."""
    for attempt in range(attempts):
        for _ in range(6):
            _tap(pad, 'dpad_left', sleep, 0.45)
        sleep(0.6)
        name = read_name() or ''
        if names_match(name, 'PlayStation Store'):
            return True
        if not name and attempt == attempts - 1:
            return False
        _tap(pad, 'ps', sleep, 3)                           # não está no menu do console: volta
    raise NotHome()


def _scan(pad, sleep, read_name, max_tiles: int, stop_at: str = '', *, stop_on_repeat=True) -> tuple[int | None, list[str]]:
    """Vai ao início da fila (Store → Novidades) e anda para a direita lendo o nome do ícone em foco."""
    anchor = read_name() or ''
    if not (names_match(anchor, 'Novidades') or names_match(anchor, "What's New")):
        if not names_match(anchor, 'PlayStation Store') and not _to_store(pad, sleep, read_name):
            return None, []                                 # OCR indisponível: o chamador usa a posição
        _tap(pad, 'dpad_right', sleep)                       # Novidades
        anchor = read_name() or ''
    names: list[str] = []
    games = 0
    for i in range(1, max_tiles + MAX_APPS + 1):            # o limite conta só jogos; aplicativos não contam
        if games >= max_tiles:
            break
        _tap(pad, 'dpad_right', sleep, 1.0)                 # espera a animação do foco antes de ler
        name = read_name() or ''
        previous = names[-1] if names else anchor
        if stop_on_repeat and name and name == previous:
            _tap(pad, 'dpad_right', sleep, 1.0)             # toque perdido? tenta andar mais uma vez
            name = read_name() or ''
            if name == previous:
                break                                       # não andou: fim da fila
        names.append(name)
        if stop_at and names_match(name, stop_at):
            return i, names
        if not is_app(name):
            games += 1
    return None, names


def _open_focused(pad, state, sleep, clock, current: str, launch_timeout: float):
    _tap(pad, 'cross', sleep, 2.0)
    if current:
        _tap(pad, 'cross', sleep)                           # "Fechar o aplicativo atual?" → OK
    return _wait_title(state, sleep, clock, launch_timeout, current)


def _require_closed(pad, state, sleep, clock, read_screen, progress, read_name, seen):
    if not _close_running(pad, state, sleep, clock, read_screen, progress, read_name):
        message = 'Falha ao confirmar o encerramento do aplicativo; preparação interrompida.'
        progress(message)
        raise FlowError(message, seen)


def _close_running(pad, state, sleep, clock, read_screen, progress, read_name) -> bool:
    """Fecha o jogo aberto: PS (menu, foco no jogo em execução) → Options → "Fechar aplicativo" → OK.
    Só aperta ✕ se o OCR achar "Fechar aplicativo" na tela; confirma pelo console que nenhum jogo ficou aberto."""
    p = state.read()
    if p is None or (p.source == 'psn' and p.online is not True):
        return False
    if not p.title_id and not p.title_name:
        return True
    progress(f'fechando {p.title_name or p.title_id} (nenhum jogo deixado aberto)')
    _tap(pad, 'ps', sleep, 3)
    # O foco do menu pode estar em outro ícone (o último app usado vai para o início): acha o jogo aberto pelo nome.
    try:
        idx, _ = _scan(pad, sleep, read_name, 15, p.title_name or p.title_id)
    except NotHome:
        return False
    if not idx:
        return False
    _tap(pad, 'options', sleep, 2)
    text = ' '.join(read_screen() or [])
    from .vision import contains_text
    if not any(contains_text(text, label) for label in ('Fechar aplicativo', 'Close application')):
        _tap(pad, 'circle', sleep)                          # menu inesperado: volta sem fechar nada
        return False
    _tap(pad, 'cross', sleep, 2)                            # "Fechar aplicativo" é o 1º item das opções do jogo aberto
    confirmed = False
    deadline = clock() + 15
    while clock() < deadline:
        text = ' '.join(read_screen() or [])
        if not confirmed and any(contains_text(text, label) for label in
                                 ('O aplicativo será fechado', 'The application will be closed')):
            # O diálogo pode aparecer depois da animação. Só confirmar quando lido.
            _tap(pad, 'cross', sleep, 3)
            confirmed = True
        q = state.read()
        if (q is not None and not q.title_id and not q.title_name
                and (q.source != 'psn' or q.online is True)):
            return True
        sleep(2)
    return False


def _detect_ps4_code(pad, state, sleep, clock, read_name, read_screen, progress,
                     max_tiles, target, expected, path, seen, launch_timeout):
    """O nome prioriza a tentativa; só o código informado pelo console confirma.

    Guarda posições da fila inicial e acompanha o movimento do último usado
    para testar também edições diferentes com nomes iguais, sem sair do limite.
    """
    if read_screen is None:
        raise FlowError('Reconhecimento por código exige leitura da tela para fechar jogos incorretos.', seen)
    try:
        _, names = _scan(pad, sleep, read_name, max_tiles, stop_on_repeat=False)
    except NotHome:
        raise FlowError('Não consegui voltar ao menu do console para reconhecer o código.', seen)
    candidates = [i for i, name in enumerate(names) if name and not is_app(name)]
    candidates.sort(key=lambda i: not names_match(names[i], target))
    positions = list(range(len(names)))
    for candidate in candidates:
        progress(f'abrindo "{names[candidate]}" para procurar {expected}')
        try:
            anchored = _to_store(pad, sleep, read_name)
        except NotHome:
            anchored = False
        if not anchored:
            raise FlowError('Não consegui confirmar o menu do console para reconhecer o código.', seen)
        tile = positions.index(candidate) + 1
        for _ in range(tile + 1):  # Store → Novidades → posição atual do jogo
            _tap(pad, 'dpad_right', sleep)
        opened = _open_focused(pad, state, sleep, clock, '', launch_timeout)
        if opened is None:
            # Sem presença confirmada não é seguro tentar outro jogo.
            _require_closed(pad, state, sleep, clock, read_screen, progress, read_name, seen)
            raise FlowError(f'O console não informou o código após abrir "{names[candidate]}"; esperado {expected}.', seen)
        seen.append({'title_id': opened.title_id, 'title_name': opened.title_name})
        if opened.title_id == expected:
            return FlowResult(opened.title_id, opened.title_name, path, tile,
                              f'{opened.title_name or expected} ({expected}) confirmado pelo código.', seen)
        _require_closed(pad, state, sleep, clock, read_screen, progress, read_name, seen)
        path = 'outro jogo fechado'
        positions.remove(candidate)
        positions.insert(0, candidate)
    shown = ', '.join(f"{s['title_name'] or s['title_id']} ({s['title_id']})" for s in seen) or 'nenhum'
    raise FlowError(f'Código {expected} não encontrado no menu do console (até {max_tiles} jogos). Jogos abertos: {shown}.', seen)


def _by_name(pad, state, sleep, clock, read_name, progress, max_tiles, target, current, detect, expected, path, seen,
             launch_timeout, read_screen=None) -> FlowResult | None:
    """Abre pelo nome lido na tela. None = OCR indisponível/nome não achado (o chamador usa a posição)."""
    def home():
        if (current or seen_once[0]) and not _menu_anchor(read_name() or ''):
            _tap(pad, 'ps', sleep, 3)
        seen_once[0] = True

    seen_once = [False]
    progress(f'procurando "{target}" pelo nome no menu do console')
    home()
    try:
        idx, names = _scan(pad, sleep, read_name, max_tiles, target)
    except NotHome:
        raise FlowError('Não consegui voltar ao menu do console (a tela atual não é o menu). Confira a tela do console.', seen)
    if not any(names):
        return None                                         # OCR não leu nada: usa a posição
    if idx:
        for attempt in (1, 2):
            progress(f'abrindo "{names[idx - 1]}" (ícone {idx})' + (' — nova tentativa' if attempt > 1 else ''))
            opened = _open_focused(pad, state, sleep, clock, current, launch_timeout)
            if opened is not None:
                seen.append({'title_id': opened.title_id, 'title_name': opened.title_name})
                return FlowResult(opened.title_id, opened.title_name, 'outro jogo fechado' if current else path, idx,
                                  f'{opened.title_name or opened.title_id} ({opened.title_id}) aberto pelo nome (ícone {idx}).', seen)
            last = state.read()
            if last is not None and last.online is False and last.source == 'psn':
                raise FlowError(_offline_hint(last), seen)
            home()
            try:
                idx, names = _scan(pad, sleep, read_name, max_tiles, target)
            except NotHome:
                break
            if not idx:
                break
        raise FlowError(f'Selecionei "{target}" no menu, mas o console não informou o jogo aberto.', seen)
    if not detect:
        return None
    # Reconhecer sem nome igual: abre cada jogo do menu (pelo nome, ignorando aplicativos) para mostrar o código de cada um.
    for name in [n for n in names if n and not is_app(n)]:
        if any(names_match(s['title_name'], name) for s in seen):
            continue
        if current and read_screen is not None:
            _require_closed(pad, state, sleep, clock, read_screen, progress, read_name, seen)
            current, path = '', 'outro jogo fechado'
        progress(f'abrindo "{name}" para ler o código')
        home()
        try:
            idx, _ = _scan(pad, sleep, read_name, max_tiles, name)
        except NotHome:
            break
        if not idx:
            continue
        opened = _open_focused(pad, state, sleep, clock, current, launch_timeout)
        if opened is not None:
            seen.append({'title_id': opened.title_id, 'title_name': opened.title_name})
            current = opened.title_id
    closed = _close_running(pad, state, sleep, clock, read_screen, progress, read_name) if read_screen else False
    progress(f'"{target}" não encontrado pelo nome no menu do console')
    shown = ', '.join(f"{s['title_name'] or s['title_id']} ({s['title_id']})" for s in seen) or 'nenhum'
    if seen and not closed:
        shown += ' (o último jogo aberto pode ter ficado aberto no console)'
    raise FlowError(f'"{target}" não está entre os jogos do menu do console (até {max_tiles} jogos): '
                    f'{", ".join(n for n in names if n) or "nenhum nome lido"}. Jogos abertos: {shown}. '
                    'Escolha o jogo certo na lista.', seen)


def _changed(before, after, limit: float = 10.0) -> bool:
    """A tela mudou de verdade entre as duas capturas (diferença média de brilho acima do limite)?"""
    if before is None or after is None:
        return False
    try:
        from PIL import ImageChops, ImageStat
        a, b = before.convert('L'), after.convert('L')
        if a.size != b.size:
            b = b.resize(a.size)
        return ImageStat.Stat(ImageChops.difference(a, b)).mean[0] > limit
    except Exception:
        return False


def _offline_hint(p: Presence) -> str:
    conta = f' ({p.account})' if p.account else ''
    return (f'A conta PSN vinculada ao console{conta} continua offline na PSN. O perfil em uso no console precisa ser essa conta, '
            'com o status "Online" (Perfil > Definir status online). Se o console usa outro perfil, vincule a conta desse perfil '
            'no cadastro do console.')


def _ready(frame_ok: Callable[[], bool], sleep: Callable, settle: float, result: FlowResult) -> FlowResult:
    """O title ID surge no carregamento: espera assentar e exige imagem do console antes de liberar."""
    sleep(settle)
    for _ in range(10):
        if frame_ok():
            return result
        sleep(3)
    raise FlowError(f'{result.title_id} aberto, mas sem imagem do console depois do carregamento.')


def _safe_open(pad, state, frame_ok, expected, title, read_name, read_screen,
               verify_profile, sleep, clock, max_tiles, settle, launch_timeout, detect):
    """F3: somente menu reconhecido sem aplicação aberta; sem PS/fechar/OK cego."""
    from .vision import ps4_home_screen
    from .screen_guard import classify_screen

    def inconclusive():
        raise FlowError('Inconclusivo: confirme o perfil exclusivo no menu, sem jogo ou aviso aberto.')

    if detect or not expected or not title or read_name is None or read_screen is None:
        inconclusive()
    previous = None
    for tile in range(max_tiles + 2):
        p = state.read()
        if p is None or p.online is not True or p.title_id:
            inconclusive()  # inclusive o mesmo jogo; presença não prova perfil
        focus, lines = read_name(), read_screen()
        # Uma assinatura de aviso prevalece até sobre o ícone/título esperado.
        if not ps4_home_screen(focus, lines):
            inconclusive()
        if verify_profile is None or not verify_profile():
            inconclusive()
        if previous == focus:
            inconclusive()
        if names_match(focus, title):
            pad.press('cross', HOLD)  # apenas no ícone do título confirmado
            deadline = clock() + launch_timeout
            while clock() < deadline:
                sleep(2)
                lines = read_screen()
                kind = classify_screen(lines, title)
                if kind == 'TELA_DE_SISTEMA':
                    inconclusive()
                p = state.read()
                if p and p.title_id and p.title_id != expected:
                    inconclusive()
                if p and p.title_id == expected:
                    sleep(settle)
                    if frame_ok() and classify_screen(read_screen(), title) == 'JOGO_ESPERADO':
                        return FlowResult(expected, p.title_name, 'menu', tile,
                                          'Jogo e perfil confirmados no preparo seguro.')
                    inconclusive()
            inconclusive()
        previous = focus
        pad.press('dpad_right', HOLD)
        sleep(1)
    inconclusive()
