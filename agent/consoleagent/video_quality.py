"""#358: experimento local por console. Nunca ler parâmetros de qualidade da oferta.

Cada opção pode ser comparada isoladamente; ausência de enabled=true preserva o legado.
"""
from dataclasses import dataclass, field, fields
import math
import logging
import re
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
    # #363 fase 2 (ambas desligadas por padrao; comportamento da fase 1 inalterado):
    fast_start: bool = False   # rota direta saudavel: parte do teto e nao oscila com dips do REMB
    stable_fps: bool = False   # nao cai para 30 FPS por dip curto de REMB em rota direta saudavel
    host_sampling: bool = field(default=True, kw_only=True)  # opt-out da consulta periódica nvidia-smi
    mobile_capacity_fallback: bool = False  # F1.4: fallback por oferta; off preserva #470.
    fast_ramp: bool = False  # F2.1: uma subida inicial, somente com piso saudável no teto.

    fast_ramp_window_seconds: int = 30  # F2.1b: prazo desde o primeiro quadro, 1..60 s.

    @classmethod
    def from_local(cls, raw):
        if raw is None:
            return cls()
        if not isinstance(raw, dict) or set(raw) - {f.name for f in fields(cls)}:
            raise ValueError('video_quality_experiment deve conter apenas opcoes conhecidas.')
        if 'host_sampling' in raw and type(raw['host_sampling']) is not bool:
            logging.getLogger(__name__).warning('host_sampling')
            raw = dict(raw, host_sampling=True)
        value = cls(**raw)
        for key in ('enabled','spatial_aq','stabilize_remb','fast_start','stable_fps','fast_ramp','mobile_capacity_fallback'):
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
        if type(value.fast_ramp_window_seconds) is not int or not 1 <= value.fast_ramp_window_seconds <= 60:
            raise ValueError('video_quality_experiment.fast_ramp_window_seconds deve estar entre 1 e 60.')
        return value

    def ceiling(self, fps, width):
        # Eleva o teto disponível, nunca a taxa mínima garantida. A oferta/painel
        # ainda pode impor teto menor; banda e perdas continuam regulando a taxa.
        if fps > 30 or width >= 1920:
            return max(8000, self.max_kbps)
        return min(6000, self.max_kbps)


def console_config_candidates(console_id, body):
    body = body if isinstance(body, dict) else {}
    target = body.get('target')
    target = target if isinstance(target, dict) else {}
    settings = body.get('settings')
    settings = settings if isinstance(settings, dict) else {}
    candidates = [('console_id',console_id,None)]
    for field in ('console_identifier','console_name'):
        candidates.extend((field,source.get(field),source.get('console_name_unique'))
                          for source in (target,settings,body))
    return candidates


CONSOLE_FLAGS = (
    'video_quality_experiment', 'controls_robust_enabled',
    'sender_perf_counter_enabled', 'ps5_congestion_feedback',
    'socket_rcvbuf_bytes', 'peer_queue_size', 'n8_passthrough_lab_enabled', 'n12_auto_video',
)


def _select_console_flag(cfg, console_id, body, option):
    """Uma seleção compartilhada, preservando metadados da telemetria legada."""
    first_match = None
    for source, value, unique in console_config_candidates(console_id, body):
        if not isinstance(value, str) or not value.strip():
            continue
        key = value.strip()
        local = cfg.consoles.get(key)
        if not isinstance(local, dict):
            continue
        if first_match is None:
            first_match = (key, source)
        if option in local:
            if source == 'console_name' and unique is not True:
                reason = 'nome_ambiguo' if unique is False else 'unicidade_nao_confirmada'
                return None, key, reason
            return local[option], key, source
    key, source = first_match or (None, 'none')
    return None, key, source


def resolve_console_flag(cfg, console_id, body, option, *, with_source=False):
    """UUID > identificador > nome único; ausência preserva o legado desligado.

    Inteiros são opt-in; qualidade usa seu parser e as demais flags são bools
    estritos. with_source mantém chave/origem da telemetria de qualidade.
    """
    raw, key, source = _select_console_flag(cfg, console_id, body, option)
    integer_ranges = {'socket_rcvbuf_bytes': (262144, 8388608), 'peer_queue_size': (128, 8192)}
    if option == 'video_quality_experiment':
        result = QualityExperiment.from_local(raw)
    elif option == 'n12_auto_video':
        from .config import ConfigError, N12Config
        try:
            result = N12Config.from_local(raw)
        except ConfigError:
            logging.getLogger(__name__).warning('n12_auto_video invalido; usando configuracao padrao')
            result = N12Config()
    elif option in integer_ranges:
        result = 0
        if source not in ('nome_ambiguo', 'unicidade_nao_confirmada') and key is not None and option in cfg.consoles[key]:
            low, high = integer_ranges[option]
            if type(raw) is int and (raw == 0 or low <= raw <= high):
                result = raw
            else:
                logging.getLogger(__name__).warning(option)
    else:
        result = raw is True
    return (result, key, source) if with_source else result


def resolve_for_console(cfg, console_id, body):
    """Compatibilidade com consumidores da qualidade e sua telemetria."""
    return resolve_console_flag(cfg, console_id, body, 'video_quality_experiment', with_source=True)


def validate_console_flags(cfg, console_id, body, *, warned=None):
    """Diagnóstico não bloqueante; create_app fornece o estado de deduplicação.

    Sem catálogo global: somente aliases do connect são diagnosticados.
    """
    warned = warned if warned is not None else set()
    name = None

    def warn(reason, key):
        identity = (console_id, reason, key)
        if identity not in warned:
            warned.add(identity)
            safe_key = key if reason == 'flag_divergente' and key in CONSOLE_FLAGS else _log_key(key)
            logging.getLogger(__name__).warning(
                '%s chave=%s console=%s', reason, safe_key, _log_key(name))

    try:
        candidates = [(source, value.strip(), unique)
                      for source, value, unique in console_config_candidates(console_id, body)
                      if isinstance(value, str) and value.strip()]
        name = next((value for source, value, _ in candidates if source == 'console_name'), None)
        entries = [(source, key, unique, cfg.consoles.get(key))
                   for source, key, unique in candidates]
        known = any(isinstance(entry, dict) for _, _, _, entry in entries)
        uuid_entry = cfg.consoles.get(console_id.strip()) if isinstance(console_id, str) else None
        for source, key, unique, entry in entries:
            if not known:
                warn('alias_desconhecido', key)
            if source == 'console_name':
                if unique is False:
                    warn('nome_ambiguo', key)
                if isinstance(uuid_entry, dict) and isinstance(entry, dict):
                    for option in CONSOLE_FLAGS:
                        if option in uuid_entry and option in entry and uuid_entry[option] != entry[option]:
                            warn('flag_divergente', option)
    except Exception:  # Diagnóstico nunca pode derrubar uma sessão nem expor a exceção.
        warn('diagnostico_indisponivel', None)


def for_console(cfg, console_id, body):
    return resolve_for_console(cfg,console_id,body)[0]


def _log_key(value):
    # Só nomes operacionais conhecidos/UUIDs: não imprimir DUID, tokens ou nomes pessoais.
    if isinstance(value,str) and (re.fullmatch(r'PS[45]-[A-Za-z0-9_-]{1,48}',value)
            or re.fullmatch(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}',value)):
        return value
    return 'nenhuma' if value is None else 'chave_local_opaca'


def log_experiment(console_id, quality, key, source):
    if not isinstance(quality,QualityExperiment):
        quality = QualityExperiment()
    rejected_name = source in ('nome_ambiguo','unicidade_nao_confirmada')
    reason = source if rejected_name else ('configuracao_local' if quality.enabled else 'flag_desligada_ou_ausente')
    origin = 'console_name' if rejected_name else source
    logging.getLogger(__name__).info(
        'video_quality_experiment aplicado=%s console_id=%s chave_config=%s origem=%s perfil=%s preset=%s motivo=%s',
        str(quality.enabled).lower(),_log_key(console_id),_log_key(key),
        origin if origin in ('console_id','console_identifier','console_name') else 'none',
        quality.profile if quality.enabled else 'legado',quality.preset if quality.enabled else 'legado',reason)


class DirectFloor:
    """Piso só sob evidência recente: rota direta, RR sem perda e RTT <= 20 ms.

    NACK/PLI/FIR suspendem o piso legado; fast ignora PLI/FIR isolados.
    Não supõe que TURN, silêncio RTCP ou RTT
    desconhecido representem rede saudável. Não interfere nos controles.

    #363 ``fast=True``: o piso é o teto da sessão (``bitrate`` é ajustado após o
    teto ser conhecido). "Direto" é só o tipo de candidato ICE (não prova LAN),
    então NUNCA se assume saúde: sem RR e RTT válidos recebidos não há piso (o
    REMB conduz a largada). Além do limite de 20 ms, um RTT que sobe mais de
    ``rtt_rise`` acima do mínimo observado na sessão (fila crescendo, ainda sem
    perda) derruba o piso. Histerese: após dano o piso só volta depois de
    ``recover`` segundos limpos, evitando sobe/desce (e IDR) a cada dip.
    """
    def __init__(self, bitrate, now=time.monotonic, *, fast=False, recover=8.0, rtt_rise=.010):
        self.bitrate, self.now = bitrate, now
        self.fast, self.recover, self.rtt_rise = fast, recover, rtt_rise
        self.seen = self.damaged = -math.inf
        self.loss = None
        self.rtt_min = math.inf
        self.on_zero = None   # F0.1: observador opcional do motivo de piso=0 (só telemetria)
        self.last_zero_reason = None

    def _zero(self, reason):
        changed, self.last_zero_reason = reason != self.last_zero_reason, reason
        if changed and self.on_zero is not None:   # conta transições, não cada avaliação
            try:
                self.on_zero(reason)
            except Exception:  # noqa: BLE001 - telemetria nunca altera o piso
                pass
        return 0

    def report(self, loss):
        self.loss, self.seen = loss, self.now()
        if self.fast and loss:
            self.damaged = self.seen

    def damage(self):
        self.damaged = self.now()

    def congested(self):
        """Dano recente explícito, separado da mera ausência de piso/RR."""
        return self.now() - self.damaged <= 3

    def value(self, route, rtt):
        now = self.now()
        if route != 'direto':
            return self._zero('route')
        if now - self.seen > 3:
            return self._zero('no_rr')
        if not (rtt is not None and math.isfinite(rtt) and rtt >= 0):
            return self._zero('no_rtt')
        if self.fast:
            self.rtt_min = min(self.rtt_min, rtt)
            if rtt > .020:
                self.damaged = now
                return self._zero('rtt_high')
            if rtt - self.rtt_min > self.rtt_rise:
                self.damaged = now        # atraso subindo sem perda: nao mascarar congestionamento
                return self._zero('rtt_rise')
        if self.loss != 0:
            return self._zero('loss')
        if rtt > .020:
            return self._zero('rtt_high')
        if now - self.damaged <= (self.recover if self.fast else 3):
            return self._zero('recovering')
        self.last_zero_reason = None
        return self.bitrate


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
        elif not floor.fast and isinstance(packet,rtp.RtcpPsfbPacket) and packet.media_ssrc in (0,ssrc):
            # PLI/FIR pede recuperação do decodificador, não prova congestionamento.
            # No fast_start a perda real (RR/NACK) e RTT ainda retiram o piso.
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
