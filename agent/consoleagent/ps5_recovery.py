"""Recuperação de tela PS5, exclusivamente a partir de um evento de queda."""
from __future__ import annotations

import base64
import io
import logging
import time

import httpx

log = logging.getLogger(__name__)

# A quarta (e última) leitura do evento não pode pegar o jogo ainda abrindo.
REOPEN_SETTLE_SECONDS = 15
REOPEN_SETTLE_MIN_SECONDS = 5
FINAL_READING_RESERVE_SECONDS = 12


def log_reported_state(runtime, state):
    """Registra o que o agente entregou à API, só quando muda."""
    if state != getattr(runtime, '_reported_screen_state', None):
        runtime._reported_screen_state = state
        log.info('event=ps5_screen_recovery.reported state=%s', state or 'none')


def verify_recovery(before, next_frame, classify, reopen, wait_reconnected, alive, *, settle=lambda seconds: True,
                    remaining=lambda: float('inf')):
    """Reabertura exige prova positiva; falhas encerram a verificação.

    Registra só rótulos e motivos: nunca a imagem nem a resposta bruta do provedor.
    """
    def read(stage, image):
        reading = classify(image)
        screen, confidence = reading or ('none', 'none')
        log.info('event=ps5_screen_recovery.reading stage=%s screen=%s confidence=%s', stage, screen, confidence)
        return reading

    def stop(reason):
        log.info('event=ps5_screen_recovery.stopped reason=%s', reason)
        return 'failed'

    try:
        if before is None or not alive():
            return stop('no_frame_before_or_cancelled')
        first = read('before', before)
        if first not in (('game', 'high'), ('other', 'high')) or not alive():
            return stop('inconclusive_or_cancelled')
        if not wait_reconnected() or not alive():
            return stop('no_reconnection_or_cancelled')
        if not settle(3) or not alive():
            return stop('cancelled')
        frame = next_frame()
        if frame is None:
            return stop('no_frame')
        reading = read('after_reconnect', frame)
        if not alive():
            return stop('cancelled')
        if reading == ('game', 'high'):
            return 'confirmed'
        if reading != ('other', 'high'):
            return stop('inconclusive_or_cancelled')
        if not settle(3) or not alive():
            return stop('cancelled')
        frame = next_frame()
        if frame is None or read('confirm_other', frame) != ('other', 'high') or not alive():
            return stop('other_not_confirmed')
        if not reopen() or not alive():
            return stop('reopen_refused_or_unconfirmed')
        wait = max(REOPEN_SETTLE_MIN_SECONDS,
                   min(REOPEN_SETTLE_SECONDS, remaining() - FINAL_READING_RESERVE_SECONDS))
        if not settle(wait) or not alive():
            return stop('cancelled')
        frame = next_frame()
        if frame is None and settle(1) and alive():
            frame = next_frame()
        if frame is None or read('after_reopen', frame) != ('game', 'high') or not alive():
            return stop('game_not_confirmed_after_reopen')
        return 'confirmed'
    except Exception as error:
        return stop(type(error).__name__)


def classify_frame(cfg, session_id, sequence, image, alive, *, request=httpx.post, sleep=time.sleep):
    """Envia somente o quadro, pela API autenticada; nunca inclui chave do provedor."""
    if not alive() or image is None:
        return None
    resized = image.copy()
    resized.thumbnail((640, 360))
    output = io.BytesIO()
    resized.convert('RGB').save(output, format='JPEG', quality=75)
    payload = {'session_id': session_id, 'agent_sequence': sequence,
               'image_base64': base64.b64encode(output.getvalue()).decode('ascii')}
    for _ in range(10):
        if not alive():
            return None
        try:
            response = request(cfg.api_url.rstrip('/') + '/agents/ps5-disconnect-screen',
                headers={'Authorization': f'Bearer {cfg.agent_token}'}, json=payload, timeout=12)
            if response.status_code == 403:
                sleep(2)  # a queda ainda pode estar sendo registrada pelo worker da API
                continue
            if response.status_code != 200:
                return None
            data = response.json()
            screen, confidence = data.get('screen'), data.get('confidence')
            if screen in ('game', 'other', 'uncertain') and confidence in ('high', 'low'):
                return screen, confidence
            return None
        except (httpx.HTTPError, ValueError, TypeError, KeyError):
            return None
    return None
