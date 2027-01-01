"""Heartbeat: avisa a API LocaPlay que o agente está online (POST /agents/heartbeat com o token agente→API)."""
from __future__ import annotations

import logging
import threading

import httpx

from . import VERSION
from .config import AgentConfig
from .console_ui import format_connection_state, format_error

log = logging.getLogger('consoleagent.heartbeat')


def _payload(metrics) -> dict:
    body = {'agent_version': VERSION, 'consoles': []}
    if metrics is not None:
        try:
            collected = metrics()
            if collected:
                body['metrics'] = collected
        except Exception as error:  # noqa: BLE001 - métrica nunca derruba o heartbeat
            log.debug('Métricas indisponíveis (%s).', type(error).__name__)
    return body


def send_once(cfg: AgentConfig, client: httpx.Client | None = None, metrics=None) -> tuple[bool, str]:
    own = client is None
    client = client or httpx.Client(timeout=10)
    try:
        payload = _payload(metrics)
        if getattr(cfg, 'mel0049_gate_enabled', False) is True:
            from .boot_identity import BOOT_ID
            payload['agent_boot_id'] = BOOT_ID
        r = client.post(f'{cfg.api_url}/agents/heartbeat', json=payload,
                        headers={'Authorization': f'Bearer {cfg.agent_token}'})
        if r.status_code == 200:
            try:
                body = r.json()
                capacity = body.get('max_simultaneous_consoles') if isinstance(body, dict) else None
                if type(capacity) is int and 1 <= capacity <= 2147483647:
                    from .n12_slots import NVENC_SLOTS
                    NVENC_SLOTS.set_capacity(capacity)
                else:
                    log.warning('Heartbeat com capacidade inválida; mantendo último limite conhecido.')
            except ValueError:
                log.warning('Heartbeat sem capacidade válida; mantendo último limite conhecido.')
            return True, 'ok'
        try:
            detail = r.json().get('detail') or r.text
        except ValueError:
            detail = r.text
        return False, f'API respondeu {r.status_code}: {detail}'
    except httpx.HTTPError as e:
        return False, f'API inacessível ({e.__class__.__name__}) em {cfg.api_url}'
    finally:
        if own:
            client.close()


class Heartbeat(threading.Thread):
    def __init__(self, cfg: AgentConfig):
        super().__init__(name='heartbeat', daemon=True)
        self.cfg = cfg
        self.stop_event = threading.Event()
        self.last_ok: bool | None = None
        self.metrics = None  # definido depois que o servidor do agente existe

    def run(self) -> None:
        with httpx.Client(timeout=10) as client:
            while not self.stop_event.is_set():
                ok, msg = send_once(self.cfg, client, self.metrics)
                if ok != self.last_ok:  # só registra mudanças, para não poluir o log
                    if ok:
                        log.info('%s', format_connection_state('online'))
                    else:
                        log.warning('%s (motivo: %s)', format_error(msg), msg)
                    self.last_ok = ok
                self.stop_event.wait(self.cfg.heartbeat_seconds)

    def stop(self) -> None:
        self.stop_event.set()
