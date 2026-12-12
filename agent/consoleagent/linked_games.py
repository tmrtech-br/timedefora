"""Abertura pela fileira: um título vinculado, um X, sem fallback por posição.

Reconhecimento fecha somente o jogo que acabou de confirmar. Capturas nunca
fazem parte do resultado; o chamador pode mantê-las no diagnóstico local.
"""
import time
from dataclasses import replace

from .presence import normalize_title
from .standard_flow import (FlowError, FlowResult, _tap, is_app, _close_running,
                            _ps5_snapshot, close_ps5_game, MAX_APPS, PS5_HOME_HOLD_SECONDS)
from .vision import normalize, ps4_home_screen, PS5_HOME_BLOCKED


class LinkedGameMissing(FlowError):
    """Ausência comprovada na fileira: pode continuar o lote."""


class LinkedCodeMismatch(FlowError):
    """Nunca autoriza mídia; exige revisão do vínculo."""


def presence_summary(state) -> str:
    """Resumo seguro da presença para o diagnóstico (nome/código do app aberto; nunca imagem nem token)."""
    if state is None:
        return 'Presença: indisponível (não foi possível ler o estado do console).'
    if state.online is not True:
        return 'Presença: console offline ou em repouso.'
    app = ' / '.join(str(v) for v in (getattr(state, 'title_name', None), getattr(state, 'title_id', None)) if v)
    return f'Presença: online com aplicativo aberto ({app}). Feche o jogo no console e repita.' if app         else 'Presença: online.'


def _save_diagnostic_frame(image, prefix: str = 'tela-nao-reconhecida') -> None:
    """Guarda a última tela não reconhecida (só neste PC) para diagnóstico; mantém 5 arquivos. Nunca falha o fluxo."""
    try:
        import os
        from pathlib import Path
        if image is None:
            return
        base = os.environ.get('LOCALAPPDATA') or os.path.expanduser('~')
        folder = Path(base) / 'Timedefora' / 'diag'
        folder.mkdir(parents=True, exist_ok=True)
        image.save(folder / f'{prefix}-{time.strftime("%Y%m%d-%H%M%S")}.png')
        for old in sorted(folder.glob(f'{prefix}-*.png'))[:-5]:
            old.unlink(missing_ok=True)
    except Exception:
        pass


def open_linked_game(pad, state, frame_ok, expected, target, *, platform,
                     detect=False, screen=None, read_name=None, read_screen=None,
                     sleep=time.sleep, clock=time.monotonic, progress=lambda s: None,
                     max_tiles=15, timeout=30, settle=0, verify_profile=None, row_snapshot=None):
    if platform not in ('PS4', 'PS5') or not target or is_app(target):
        raise FlowError('Jogo vinculado ou plataforma inválidos.')
    if not detect and not normalize_title(expected):
        raise FlowError('Código salvo inválido; revise o reconhecimento.')
    before = state.read()
    resuming = bool(not detect and before and before.title_id == expected)
    if (before is None or before.online is not True
            or ((before.title_id or before.title_name) and not resuming)):
        raise FlowError('Reconhecimento/abertura exige presença online sem aplicativo aberto. '
                        + presence_summary(before))

    def home():
        if platform == 'PS5':
            kind, focus, snapshot_image = _ps5_snapshot(screen, sleep, clock)
            valid = kind == 'home'
            seen = f"tipo={kind}, foco={str(focus or '')[:40]!r}"
            if not valid or not focus:
                _save_diagnostic_frame(snapshot_image)
        else:
            if row_snapshot is not None:
                focus, lines = row_snapshot()
            else:
                focus = read_name() if read_name else ''
                lines = read_screen() if read_screen else []
            valid = ps4_home_screen(focus, lines)
            text = normalize(' '.join(lines))
            valid = valid and not any(word in text for word in PS5_HOME_BLOCKED)
            valid = valid and not any(word in text for word in (
                'atualiza', 'update', 'instalar', 'install', 'comprar', 'purchase',
                'termos', 'terms', 'aceitar', 'accept', 'licenca', 'license'))
            seen = f"foco={str(focus or '')[:40]!r}, linhas={len(lines)}"
        if not valid or not focus:
            raise FlowError(f'Tela não reconhecida ({seen}); fila interrompida sem confirmar avisos.')
        if verify_profile is not None and not verify_profile():
            raise FlowError('Perfil exclusivo não confirmado; abertura interrompida.')
        return focus

    def game_screen(name):
        lines = read_screen() if read_screen else []
        text = normalize(' '.join(lines))
        if any(word in text for word in (
                'atualizacao', 'update', 'instalar', 'install', 'comprar',
                'purchase', 'termos', 'terms', 'aceitar', 'accept',
                'licenca', 'license', 'aviso', 'warning', 'confirmar',
                'cancelar', 'erro', 'error', 'controle sem fio')):
            raise FlowError('Aviso na tela; fila interrompida sem apertar X.')
        if platform == 'PS5':
            try:
                kind, _, _ = _ps5_snapshot(screen, sleep, clock)
            except FlowError as error:
                if 'Uso remoto' in str(error):
                    raise
                # Tela de carregamento/transição ilegível: o jogo ainda não está visível; segue esperando.
                return False
            if kind != 'other':
                return False
            # Jogo real não mostra o título na abertura (logos, créditos): a presença com o código
            # já prova qual aplicativo roda; aqui basta tela que não é inicial/Central/aviso, com imagem válida.
            return frame_ok()
        elif ps4_home_screen(target, lines):
            return False
        return frame_ok() and name in {normalize(line) for line in lines}

    progress('lendo nomes da fileira')
    try:
        focus = home()
    except FlowError:
        if not resuming or not game_screen(normalize(target)):
            raise
        if platform == 'PS5':
            pad.press('ps', PS5_HOME_HOLD_SECONDS)
            sleep(2)
        else:
            _tap(pad, 'ps', sleep, 3)
        focus = home()
    limit = max(1, min(15, max_tiles)) + MAX_APPS
    # Confirmar o começo sem PS, seleção de usuário ou confirmação de avisos.
    repeats = 0
    anchors = {'playstation store'} if platform == 'PS4' else {
        'playstation store', 'playstation plus', 'ps store', 'ps plus', 'store'}
    for _ in range(limit + 2):
        previous = normalize(focus)
        _tap(pad, 'dpad_left', sleep)
        focus = home()
        repeats = repeats + 1 if normalize(focus) == previous else 0
        if repeats >= 2 and normalize(focus) in anchors:
            break
    else:
        raise FlowError('Começo da fileira não confirmado; nenhum jogo aberto.')
    visited = set()
    for tile in range(limit):
        focus = home()
        name = normalize(focus)
        if name in visited:
            break
        visited.add(name)
        if name == normalize(target) and not is_app(focus):
            # Presença pode demorar: reler a tela antes do único X de abertura.
            p = state.read()
            if (p is None or p.online is not True
                    or ((p.title_id or p.title_name) and not (resuming and p.title_id == expected))):
                raise FlowError('Aplicativo ou presença mudou antes da abertura.')
            if home() != focus:
                raise FlowError('Foco mudou antes da abertura.')
            progress('abrindo o jogo vinculado e conferindo o código')
            _tap(pad, 'cross', sleep, 2)
            # PS5 pela PSN: abrir o jogo e a presença com o código podem levar mais de 30 s.
            deadline = clock() + (max(timeout, 60) if platform == 'PS5' else timeout)
            seen_code = seen_visible = False
            while clock() < deadline:
                p = state.read()
                if p and p.online is True and normalize_title(p.title_id) and expected and p.title_id != expected:
                    raise LinkedCodeMismatch('Código diferente do salvo; jogo bloqueado para revisão.')
                visible = game_screen(name)
                seen_code = seen_code or bool(p and p.online is True and normalize_title(p.title_id))
                seen_visible = seen_visible or bool(visible)
                if p and p.online is True and normalize_title(p.title_id):
                    if visible:
                        sleep(settle)
                        current = state.read()
                        if current and current.online is True and current.title_id and current.title_id != p.title_id:
                            raise LinkedCodeMismatch('Código mudou após a abertura; jogo bloqueado para revisão.')
                        if (current is None or current.online is not True
                                or current.title_id != p.title_id or not game_screen(name)):
                            raise FlowError('Jogo ou imagem mudou após a abertura.')
                        if detect:
                            progress('fechando o jogo confirmado')
                            class ClosingState:
                                def read(self):
                                    current = state.read()
                                    if current and current.title_id:
                                        if current.title_id != p.title_id:
                                            raise LinkedCodeMismatch('Aplicativo mudou antes do fechamento; revise o console.')
                                        return replace(current, title_name=focus)
                                    return current
                            if platform == 'PS5':
                                close_ps5_game(pad, ClosingState(), focus, screen, sleep=sleep, clock=clock)
                            elif not _close_running(pad, ClosingState(), sleep, clock, read_screen, progress, home):
                                raise FlowError('Fechamento não confirmado; fila interrompida.')
                        return FlowResult(p.title_id, focus, 'fileira vinculada', tile,
                                          'Nome da fileira e código confirmados pelo console.')
                sleep(2)
            if platform == 'PS5' and screen is not None:
                try:
                    _save_diagnostic_frame(screen(), 'abertura-inconclusiva')
                except Exception:
                    pass
            raise FlowError('Abertura inconclusiva (presença com código=%s, jogo visível na tela=%s); nenhum outro X enviado.'
                            % ('sim' if seen_code else 'não', 'sim' if seen_visible else 'não'))
        _tap(pad, 'dpad_right', sleep)
    raise LinkedGameMissing('Jogo vinculado ausente da fileira; nenhum jogo aberto.')
