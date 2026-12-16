"""F1.2: shim privado por sender, restrito ao contrato aiortc 1.17.0.

Nunca altera time, a classe RTCRtpSender ou os globais do módulo aiortc.
As três rotinas precisam compartilhar a origem QPC (RTP, SR e RTT).
"""
import copy
import logging
import time
import weakref
from types import FunctionType, MethodType, SimpleNamespace

log = logging.getLogger(__name__)
SUPPORTED_VERSION = '1.17.0'
_METHODS = ('_run_rtp', '_run_rtcp', '_handle_rtcp_packet')


def attach_sender_clock(sender, enabled=False):
    """Instala antes de send()/observadores; versão desconhecida mantém legado.

    DLSR maior que o tempo decorrido é uma amostra inválida: preserva o RTT
    anterior (ou None), sem transformar feedback impossível em rede saudável.
    Os demais campos do relatório continuam sendo processados normalmente.
    """
    if enabled is not True:
        return False
    import aiortc
    from aiortc import RTCRtpSender
    from aiortc.rtp import RtcpRrPacket, RtcpSrPacket

    if aiortc.__version__ != SUPPORTED_VERSION:
        log.warning('sender_clock aplicado=false motivo=versao_aiortc_incompativel')
        return False
    if getattr(sender, '_f12_rtt_clock', None) is not None:
        return True
    if (type(sender) is not RTCRtpSender or sender._RTCRtpSender__started
            or any(name in sender.__dict__ for name in _METHODS)):
        log.warning('sender_clock aplicado=false motivo=contrato_sender_incompativel')
        return False
    now = time.perf_counter
    proxy = weakref.proxy(sender)
    methods = {}
    for name in _METHODS:
        original = getattr(RTCRtpSender, name)
        namespace = dict(original.__globals__, time=SimpleNamespace(monotonic=now))
        cloned = FunctionType(original.__code__, namespace, original.__name__,
                              original.__defaults__, original.__closure__)
        methods[name] = MethodType(cloned, proxy)
    handle = methods['_handle_rtcp_packet']

    async def valid_rtt(packet):
        if isinstance(packet, (RtcpRrPacket, RtcpSrPacket)):
            reports = []
            for report in packet.reports:
                sent = proxy._RTCRtpSender__lsr_time
                if (report.ssrc == proxy._ssrc and report.lsr == proxy._RTCRtpSender__lsr
                        and report.dlsr and sent is not None
                        and now() - sent < report.dlsr / 65536):
                    report = copy.copy(report)
                    report.dlsr = 0
                reports.append(report)
            packet = copy.copy(packet)
            packet.reports = reports
        await handle(packet)

    methods['_handle_rtcp_packet'] = valid_rtt
    sender.__dict__.update(methods)
    sender._f12_rtt_clock = now
    log.info('sender_clock aplicado=true shim=f12-v1 aiortc=1.17.0')
    return True
