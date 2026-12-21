"""Recuperação de tela PS5, exclusivamente a partir de um evento de queda."""
from __future__ import annotations

import base64
import io
import time

import httpx


def verify_recovery(before, next_frame, classify, reopen, wait_reconnected, alive, *, settle=lambda seconds: True):
    """Reabertura exige prova positiva; falhas encerram a verificação."""
    try:
        if before is None or not alive():
            return 'failed'
        first = classify(before)
        if first not in (('game', 'high'), ('other', 'high')) or not alive():
            return 'failed'
        if not wait_reconnected() or not alive():
            return 'failed'
        if not settle(3) or not alive():
            return 'failed'
        frame = next_frame()
        if frame is None:
            return 'failed'
        reading = classify(frame)
        if not alive():
            return 'failed'
        if reading == ('game', 'high'):
            return 'confirmed'
        if reading != ('other', 'high'):
            return 'failed'
        if not settle(3) or not alive():
            return 'failed'
        frame = next_frame()
        if frame is None or classify(frame) != ('other', 'high') or not alive():
            return 'failed'
        if not reopen() or not alive():
            return 'failed'
        if not settle(5) or not alive():
            return 'failed'
        frame = next_frame()
        if frame is None and settle(1) and alive():
            frame = next_frame()
        if frame is None or classify(frame) != ('game', 'high') or not alive():
            return 'failed'
        return 'confirmed'
    except Exception:
        return 'failed'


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
