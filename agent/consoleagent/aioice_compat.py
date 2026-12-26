"""Compatibilidade auditada para o fechamento de sockets do aioice 0.15.1 (card #470).

StunProtocol.close() espera connection_lost() sem limite. Quando o aviso não chega, o
RTCPeerConnection.close() fica preso e o vídeo só volta com o reinício do agente. Aqui a
espera tem limite: vencido o prazo, o socket é abortado e o fechamento é concluído.
Depende de atributos privados; versões não auditadas falham antes de abrir mídia.
"""
import asyncio
import logging
import threading

log = logging.getLogger('consoleagent')

CLOSE_SECONDS = 5
# Card 449: na queda de rede a vaga de vídeo volta em até 20 s (padrão do aioice: ~35 s).
CONSENT_INTERVAL = 4
CONSENT_FAILURES = 3
_install_lock = threading.Lock()


async def _bounded_close(self):
    self.transport.close()
    closed = self._StunProtocol__closed
    # asyncio.wait não cancela o Future compartilhado quando o prazo vence.
    done, _ = await asyncio.wait({closed}, timeout=CLOSE_SECONDS)
    if done:
        return
    log.warning('event=webrtc.aioice_close_forcado limite_s=%s', CLOSE_SECONDS)
    transport = self.transport
    # TurnTransport não tem abort(): o socket real pertence ao protocolo interno.
    inner = getattr(transport, '_TurnTransport__inner_protocol', None)
    try:
        (inner.transport if inner is not None else transport).abort()
    except Exception:
        log.warning('event=webrtc.aioice_close_forcado motivo=abort_falhou', exc_info=True)
    self.connection_lost(None)  # idempotente: um aviso atrasado do transporte é ignorado


def ensure_bounded_close():
    """Instala uma única vez."""
    import aioice
    import aioice.ice
    from aioice.ice import StunProtocol

    if aioice.__version__ != '0.15.1':
        raise RuntimeError('Limite de fechamento ICE exige aioice 0.15.1.')
    with _install_lock:
        StunProtocol.close = _bounded_close
        aioice.ice.CONSENT_INTERVAL = CONSENT_INTERVAL
        aioice.ice.CONSENT_FAILURES = CONSENT_FAILURES
