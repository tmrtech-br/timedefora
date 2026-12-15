"""#358: experimento local por console. Nunca ler parâmetros de qualidade da oferta.

Cada opção pode ser comparada isoladamente; ausência de enabled=true preserva o legado.
"""
from dataclasses import dataclass, fields
import math
import time


@dataclass(frozen=True)
class QualityExperiment:
    enabled: bool = False
    mode: str = 'encode'
    profile: str = 'main'
    source_resolution: str = 'inherit'
    preset: str = 'p5'
    vbv_seconds: float = 1.0
    spatial_aq: bool = True
    stabilize_remb: bool = True
    max_kbps: int = 8000
    direct_floor_kbps: int = 4000

    @classmethod
    def from_local(cls, raw):
        if raw is None:
            return cls()
        if not isinstance(raw, dict) or set(raw) - {f.name for f in fields(cls)}:
            raise ValueError('video_quality_experiment deve conter apenas opcoes conhecidas.')
        value = cls(**raw)
        for key in ('enabled','spatial_aq','stabilize_remb'):
            if type(getattr(value,key)) is not bool:
                raise ValueError(f'video_quality_experiment.{key} deve ser booleano.')
        if value.mode not in ('encode','passthrough') or value.profile not in ('baseline','main','high'):
            raise ValueError('Modo/perfil de video_quality_experiment invalido.')
        if value.source_resolution not in ('inherit','1080p') or value.preset not in ('p4','p5'):
            raise ValueError('Resolucao/preset de video_quality_experiment invalido.')
        if (type(value.vbv_seconds) not in (int,float) or not math.isfinite(value.vbv_seconds)
                or not 1 <= value.vbv_seconds <= 2):
            raise ValueError('video_quality_experiment.vbv_seconds deve estar entre 1 e 2.')
        if type(value.max_kbps) is not int or not 8000 <= value.max_kbps <= 20000:
            raise ValueError('video_quality_experiment.max_kbps deve estar entre 8000 e 20000.')
        if (type(value.direct_floor_kbps) is not int
                or not 0 <= value.direct_floor_kbps <= min(6000,value.max_kbps)):
            raise ValueError('video_quality_experiment.direct_floor_kbps deve estar entre 0 e 6000, limitado pelo teto.')
        return value

    def ceiling(self, fps, width):
        # Eleva o teto disponível, nunca a taxa mínima garantida. A oferta/painel
        # ainda pode impor teto menor; banda e perdas continuam regulando a taxa.
        if fps > 30 or width >= 1920:
            return max(8000, self.max_kbps)
        return min(6000, self.max_kbps)


def for_console(cfg, console_id, body):
    target = body.get('target') or {}
    settings = body.get('settings') or {}
    ident = target.get('console_identifier') or settings.get('console_identifier') or body.get('console_identifier') or ''
    local = cfg.consoles.get(str(ident).strip()) or cfg.consoles.get(console_id) or {}
    return QualityExperiment.from_local(local.get('video_quality_experiment'))


class DirectFloor:
    """Piso só sob evidência recente: rota direta, RR sem perda e RTT <= 20 ms.

    NACK/PLI/FIR suspendem o piso. Não supõe que TURN, silêncio RTCP ou RTT
    desconhecido representem rede saudável. Não interfere nos controles.
    """
    def __init__(self, bitrate, now=time.monotonic):
        self.bitrate, self.now = bitrate, now
        self.seen = self.damaged = -math.inf
        self.loss = None

    def report(self, loss):
        self.loss, self.seen = loss, self.now()

    def damage(self):
        self.damaged = self.now()

    def value(self, route, rtt):
        now = self.now()
        if (route == 'direto' and self.loss == 0 and now - self.seen <= 3
                and now - self.damaged > 3 and rtt is not None
                and math.isfinite(rtt) and 0 <= rtt <= .020):
            return self.bitrate
        return 0


def attach_direct_floor(sender, floor):
    from aiortc import rtp
    from .media_telemetry import weak_callback
    original = weak_callback(sender._handle_rtcp_packet)
    ssrc = sender._ssrc

    async def handle(packet):
        if isinstance(packet,(rtp.RtcpRrPacket,rtp.RtcpSrPacket)):
            for report in packet.reports:
                if report.ssrc == ssrc:
                    floor.report(report.fraction_lost)
        elif isinstance(packet,rtp.RtcpRtpfbPacket) and packet.media_ssrc == ssrc:
            if packet.fmt == rtp.RTCP_RTPFB_NACK:
                floor.damage()
        elif isinstance(packet,rtp.RtcpPsfbPacket) and packet.media_ssrc in (0,ssrc):
            if packet.fmt in (rtp.RTCP_PSFB_PLI,rtp.RTCP_PSFB_FIR):
                floor.damage()
        await original(packet)

    sender._handle_rtcp_packet = handle


def sample_gpu():
    """Somente números agregados do host; não atribuir GPU compartilhada ao jogador."""
    import subprocess
    try:
        result = subprocess.run(['nvidia-smi', '--query-gpu=utilization.gpu,utilization.encoder,memory.used',
                                 '--format=csv,noheader,nounits'], capture_output=True, text=True,
                                timeout=2, creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if result.returncode:
            return None
        values = [float(v.strip()) for v in result.stdout.splitlines()[0].split(',')]
        if len(values) != 3 or not all(math.isfinite(v) and v >= 0 for v in values):
            return None
        return dict(gpu_pct=values[0],nvenc_pct=values[1],vram_mib=values[2])
    except (OSError,ValueError,IndexError,subprocess.TimeoutExpired):
        return None


async def report_quality_host(performance):
    import asyncio
    import json
    import logging
    while True:
        gpu = await asyncio.to_thread(sample_gpu)
        logging.getLogger(__name__).info('quality_experiment_host %s', json.dumps({
            'sessao_opaca': performance.session, 'host_shared': True, 'gpu': gpu,
            'input_latency_source': 'performance_csv_control_internal',
            'input_to_photon_ms': None}, separators=(',',':')))
        await asyncio.sleep(10)
