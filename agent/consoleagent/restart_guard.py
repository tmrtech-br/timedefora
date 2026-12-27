"""Card 468: fechamento WebRTC preso -> barra admissões e pede reinício ao vigia quando nada estiver ativo.

pc.close() preso mantém peer, encoder (NVENC) e trava do console; só o fim do processo os devolve. Este módulo
nunca encerra o processo: apenas pede ao Vigia-Reinicio.ps1, que encerra e sobe de novo. Sem vigia (ou se ele
falhar), o bloqueio e o alerta permanecem até alguém reiniciar o agente.
"""
import asyncio
import json
import logging
import os
import sys
import threading
import time
from pathlib import Path

log = logging.getLogger('consoleagent')

REFUSAL = 'O agente está aguardando reinício para recuperar o vídeo. Tente novamente em alguns minutos.'
# Comandos que encerram, consultam ou atendem uma sessão já admitida. Todo o resto é admissão (falha fechada).
ALLOWED_WHILE_BLOCKED = frozenset({'stream/stop', 'disconnect', 'input/revoke', 'input', 'health',
                                   'stream/status', 'script/status', 'metrics', 'preparation/status'})
_DOTNET_EPOCH_TICKS = 621355968000000000
_TEXT = {
    'aguardando_ociosidade': 'Vídeo preso no agente: novas sessões bloqueadas até o reinício automático, '
                             'que acontece quando não houver nada em uso.',
    'reinicio_pedido': 'Vídeo preso no agente: reinício pedido ao vigia.',
    'vigia_ausente': 'Vídeo preso no agente e o vigia de reinício não respondeu. Novas sessões bloqueadas: '
                     'reinicie o ConsoleAgent.',
    'reinicio_falhou': 'Vídeo preso no agente e o reinício automático falhou. Novas sessões bloqueadas: '
                       'reinicie o ConsoleAgent.',
}


def is_admission(action: str, body: dict) -> bool:
    if action in ('connect', 'console/prepare') and body.get('poll_only') is True:
        return False
    return action not in ALLOWED_WHILE_BLOCKED


def _request_admission(path: str) -> bool:
    """Admissões decididas só pelo caminho; comandos de console são decididos depois de ler o corpo."""
    return (path.startswith('/v1/psn/') or path == '/v1/direct-probe/offer'
            or (path.startswith('/v1/spectators/') and path.endswith('/offer')))


class AdmissionGate:
    """Barreira global: entrada, bloqueio e checagem de ociosidade usam o mesmo lock."""

    def __init__(self):
        self.lock = threading.Lock()
        self.blocked = False
        self.inflight = 0

    def enter(self, admission: bool) -> bool:
        with self.lock:
            if admission and self.blocked:
                return False
            self.inflight += 1
            return True

    def leave(self):
        with self.lock:
            self.inflight -= 1

    def block(self):
        with self.lock:
            self.blocked = True

    def unblock(self):
        with self.lock:
            self.blocked = False

    def quiet(self, idle) -> bool:
        """Só é verdadeiro já bloqueado: depois disso nenhuma admissão nova entra."""
        with self.lock:
            return self.blocked and not self.inflight and bool(idle())


class AdmissionMiddleware:
    """Conta todo pedido que muda estado (ASGI puro: não altera corpo nem cancelamento)."""

    def __init__(self, app, gate):
        self.app = app
        self.gate = gate

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or scope['method'] in ('GET', 'HEAD', 'OPTIONS'):
            return await self.app(scope, receive, send)
        if not self.gate.enter(_request_admission(scope['path'])):
            body = json.dumps({'ok': False, 'message': REFUSAL, 'state': 'unavailable',
                               'data': {'code': 'agent_restart_pending'}}).encode()
            await send({'type': 'http.response.start', 'status': 503,
                        'headers': [(b'content-type', b'application/json')]})
            return await send({'type': 'http.response.body', 'body': body})
        try:
            await self.app(scope, receive, send)
        finally:
            self.gate.leave()


class RestartVigia:
    """Mesmo protocolo do Pedir-Reinicio.ps1: arquivo vazio agente.pedido e resposta em agente.resultado."""

    def __init__(self, home: Path, eligible: bool):
        self.home = Path(home)
        self.eligible = eligible
        self.request_path = self.home / 'pedidos-reinicio' / 'agente.pedido'
        self.result_path = self.home / 'pedidos-reinicio' / 'agente.resultado'
        self.alert_path = self.home / 'agente-alerta.json'

    @classmethod
    def default(cls):
        home = os.environ.get('PAINEL_HOME')
        if not home:
            local = os.environ.get('LOCALAPPDATA')
            if not local:
                return None
            home = Path(local) / 'Timedefora'
        home = Path(home)
        # O vigia reinicia o agente instalado (agent-venv). Outra instância não pode derrubá-lo.
        return cls(home, Path(sys.prefix).resolve() == (home / 'agent-venv').resolve())

    def request(self):
        """Devolve o instante do pedido (ticks .NET) ou None quando não há como pedir."""
        if not self.eligible or not self.request_path.parent.is_dir():
            return None
        try:
            if not self.request_path.exists():
                temp = self.request_path.with_name(f'agente-{os.getpid()}.tmp')
                temp.write_bytes(b'')
                os.replace(temp, self.request_path)
            return self.request_path.stat().st_mtime_ns // 100 + _DOTNET_EPOCH_TICKS
        except OSError:
            log.warning('event=webrtc.reinicio motivo=pedido_nao_gravado')
            return None

    def pending(self) -> bool:
        return self.request_path.exists()

    def cancel(self):
        try:
            self.request_path.unlink(missing_ok=True)
        except OSError:
            pass

    def result(self, ticks):
        try:
            row = json.loads(self.result_path.read_text(encoding='utf-8-sig'))
            return row if row.get('pedido_ticks') == ticks else None
        except (OSError, ValueError, AttributeError):
            return None

    def alert(self, state):
        try:
            if state is None:
                self.alert_path.unlink(missing_ok=True)
            elif self.home.is_dir():
                self.alert_path.write_text(json.dumps({'estado': state, 'texto': _TEXT[state],
                                                       'desde': time.strftime('%d/%m %H:%M')},
                                                      ensure_ascii=False), encoding='utf-8')
        except OSError:
            log.warning('event=webrtc.reinicio motivo=alerta_nao_gravado')


class RestartRecovery:
    """Um pedido por episódio. Depois de vigia ausente ou falho não tenta de novo nem desbloqueia."""

    POLL_SECONDS = 1
    PICKUP_SECONDS = 60
    RESULT_SECONDS = 90

    def __init__(self, gate, stuck, idle, vigia):
        self.gate, self.stuck, self.idle, self.vigia = gate, stuck, idle, vigia
        self.state = None
        self.task = None

    def start(self):
        self.gate.block()
        if self.task is None or (self.task.done() and self.state is None):
            self.task = asyncio.create_task(self._run())

    def _set(self, state):
        if state == self.state:
            return
        self.state = state
        log.error('event=webrtc.reinicio estado=%s bloqueado=%s', state or 'recuperado', self.gate.blocked)
        if self.vigia is not None:
            self.vigia.alert(state)

    async def _run(self):
        try:
            self._set('aguardando_ociosidade')
            while True:
                if not self.stuck():          # o close terminou atrasado antes de qualquer pedido
                    self.gate.unblock()
                    self._set(None)
                    return
                if self.gate.quiet(self.idle):
                    break
                await asyncio.sleep(self.POLL_SECONDS)
            await self._request()
        except Exception:
            log.exception('event=webrtc.reinicio motivo=erro_no_acompanhamento')
            self._set('reinicio_falhou')

    async def _request(self):
        ticks = self.vigia.request() if self.vigia is not None else None
        if ticks is None:
            return self._set('vigia_ausente')
        self._set('reinicio_pedido')
        started = time.monotonic()
        while self.vigia.pending():
            if time.monotonic() - started >= self.PICKUP_SECONDS:
                self.vigia.cancel()           # não deixa um pedido velho valer depois
                return self._set('vigia_ausente')
            await asyncio.sleep(self.POLL_SECONDS)
        # Com sucesso este processo é encerrado durante a espera; continuar vivo é falha.
        while time.monotonic() - started < self.RESULT_SECONDS:
            row = self.vigia.result(ticks)
            if row is not None and not row.get('ok'):
                break
            await asyncio.sleep(self.POLL_SECONDS)
        self._set('reinicio_falhou')
