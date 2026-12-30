"""Configuração do agente (arquivo JSON local; nunca versionado porque contém tokens)."""
from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parent.parent / 'config.json'
DEFAULT_CHIAKI = r'C:\Program Files\chiaki-ng\chiaki.exe'


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class N12Config:
    """Opções locais por console; N12 ativo por padrão."""
    enabled: bool = True
    cpu_limit: float = 70.0
    nvenc_limit: float = 60.0
    loss_percent: float = 10.0
    rtt_ms: float = 500.0
    bad_seconds: float = 10.0
    good_seconds: float = 30.0
    cooldown_seconds: float = 60.0
    max_sample_gap: float = 2.0
    n12_relay_cap: bool = False
    n12_estimador_teto: bool = False
    estimador_inicio_seconds: float = 10.0
    estimador_sustentado_seconds: float = 20.0
    relay_cap_kbps: int = 4500
    enabled_explicit: bool = field(default=False, init=False, repr=False, compare=False)

    @classmethod
    def from_local(cls, raw):
        if raw is None:
            return cls()
        if not isinstance(raw, dict) or set(raw) - {name for name, option in cls.__dataclass_fields__.items() if option.init}:
            raise ConfigError('n12_auto_video deve conter apenas opções conhecidas.')
        value = cls(**raw)
        object.__setattr__(value, 'enabled_explicit', 'enabled' in raw)
        if type(value.enabled) is not bool:
            raise ConfigError('n12_auto_video.enabled deve ser booleano.')
        if type(value.n12_estimador_teto) is not bool:
            raise ConfigError('n12_auto_video.n12_estimador_teto deve ser booleano.')
        if type(value.n12_relay_cap) is not bool:
            raise ConfigError('n12_auto_video.n12_relay_cap deve ser booleano.')
        if type(value.relay_cap_kbps) is not int or not 1000 <= value.relay_cap_kbps <= 10000:
            raise ConfigError('n12_auto_video.relay_cap_kbps fora do intervalo permitido.')
        ranges = {'cpu_limit': (1, 100), 'nvenc_limit': (1, 100),
                  'loss_percent': (0, 100), 'rtt_ms': (1, 60000),
                  'bad_seconds': (10, 3600), 'good_seconds': (30, 3600),
                  'cooldown_seconds': (60, 3600), 'max_sample_gap': (0.1, 30),
                  'estimador_inicio_seconds': (0, 3600), 'estimador_sustentado_seconds': (10, 3600)}
        for name, (low, high) in ranges.items():
            number = getattr(value, name)
            if type(number) not in (int, float) or not math.isfinite(number) or not low <= number <= high:
                raise ConfigError(f'n12_auto_video.{name} fora do intervalo permitido.')
        return value


@dataclass
class AgentConfig:
    api_url: str                         # URL da API LocaPlay (ex.: http://127.0.0.1:8000)
    agent_token: str                     # agente → API (heartbeat). Gerado no painel.
    api_to_agent_token: str              # API → agente (comandos). Gerado no painel.
    listen_host: str = '127.0.0.1'       # em produção: atrás de HTTPS (proxy/túnel)
    listen_port: int = 8765
    heartbeat_seconds: int = 30
    discovery_timeout_seconds: float = 2.0
    chiaki_path: str = DEFAULT_CHIAKI
    # ---- Parte 2: dados que só o agente guarda, por console (chave = identificação do console no painel, ex.: "PS4-118")
    #   {"nickname": apelido no chiaki-ng, "regist_key": chave de registro (hex) para acordar,
    #    "passcode": senha de 4 dígitos do console (opcional), "profile": perfil do chiaki-ng (opcional),
    #    "host": endereço (opcional; sobrepõe o do painel), "psn_gui_steps": roteiro de teclas (rota PSN),
    #    "ps5_cloud_duid": identificador cloud PS5 escolhido explicitamente (nunca vindo do jogador),
    #    "games": {"slug-do-jogo": ["ps", "wait:2", "dpad_right", "cross"]}}
    consoles: dict = field(default_factory=dict)
    # E4: valor por console; ausência mantém o padrão desligado.
    ps5_congestion_feedback: bool = False
    wake_timeout_seconds: float = 60.0
    stream_timeout_seconds: float = 60.0
    psn_connect_attempts: int = 3              # rota PSN: tentativas (a 1ª costuma falhar com o console em repouso)
    chiaki_hide_window: bool = True            # janela do chiaki-ng fora da tela e fora da barra de tarefas
    stop_chiaki_after_session: bool = False    # padrão: mantém a conexão para o próximo jogador
    game_settle_seconds: float = 8.0           # breve estabilização antes de conferir a imagem do jogo
    require_game_script: bool = True           # sem roteiro de abertura (painel ou config.json) a preparação falha
    control_test_button: str = ''              # botão "inofensivo" apertado no teste de controles (vazio = teste não aprova)
    # ---- Vídeo no navegador (WebRTC). Use os MESMOS servidores STUN/TURN configurados na API (WEBRTC_ICE_SERVERS).
    ice_servers: list = field(default_factory=lambda: [{'urls': 'stun:stun.l.google.com:19302'}])
    video_max_width: int = 1280                # largura máxima enviada (menos = menos banda e CPU)
    video_max_kbps: int = 6000                 # teto da taxa de vídeo ao navegador (o navegador regula abaixo disso)
    video_diagnostics_enabled: bool = False   # MEL-0081: video only, independent of control trace
    control_trace_seconds: int = 120  # F0b: 1..600 s, bounded buffer
    control_trace_enabled: bool = False       # F0.3: liga control_trace (numérico, 120 s, buffer limitado) sem variável de ambiente
    performance_diagnostics_enabled: bool = False
    perf_summary_enabled: bool = False
    perf_summary_interval_s: float = 10.0
    performance_diagnostics_dir: str | None = None
    loop_watchdog_enabled: bool = False       # diagnóstico das travadas do event loop; só observa
    loop_watchdog_dir: str | None = None
    video_frame_driven_enabled: bool = False  # MEL-0082: envia o quadro quando chega do console
    video_fps_adaptive_enabled: bool = False  # MEL-0135: alterna 30/60 FPS por jogador (origem 60)
    android_disable_n12_auto_video: bool = True
    experimental_h264_passthrough: bool = False
    video_h264_passthrough_tolerant_enabled: bool = False
    video_h264_passthrough_low_seconds: float = 3.0
    n8_remb_ramp_enabled: bool = False
    n8_remb_grace_seconds: float = 25.0
    n8_remb_growth_seconds: float = 2.0
    remoteplay_idr_on_loss_enabled: bool = True  # IDR apos perda confirmada de video
    remoteplay_fec_enabled: bool = True      # recuperacao FEC de video; false desliga
    remoteplay_native_ctr: bool = False      # descriptografia Takion de recepção
    video_h264_preset: str | None = None       # null preserva o caminho original
    video_h264_hardware: str | None = None    # nvenc ou qsv, somente em sessões H.264
    video_h264_fallback_limit: int = 2  # encoders de fallback libx264 simultâneos
    video_h264_limit_bitrate: bool = False    # VBV do libx264 por sessão
    prefer_h264: bool = False                 # permite VP8 se H.264 não estiver na oferta
    stream_audio: bool = True                  # áudio da saída de som do PC (biblioteca soundcard)
    screen_guard_enabled: bool = False         # protótipo F3; QA simulado, opt-in local
    console_error_guard_enabled: bool = False  # BUG-0042: OCR local e pausa por evidência
    ps5_recovery_ai_enabled: bool = False
    ps5_controller_disconnect_trigger_enabled: bool = False
    ps5_disconnect_events_enabled: bool = False
    ps5_disconnect_capture_enabled: bool = False
    ps5_reconnect_reopen_enabled: bool = False
    exit_reopen_enabled: bool = False          # MEL-0121: reabrir o jogo se o jogador sair pelo menu (PS5 cloud)
    ps5_app_presence_enabled: bool = False     # preparo/reconhecimento PS5; PS4 e retomada preservados
    ps5_screen_timeout_seconds: float = 120.0  # prazo próprio da confirmação visual de reserva
    ps4_direct_launch_enabled: bool = False
    ps5_cloud_launch_enabled: bool = False
    ps5_psn_native_enabled: bool = False      # protótipo local MEL-0068; opt-in explícito
    mel0049_gate_enabled: bool = False        # P2: permanece desligado até autorização explícita
    mel0049_guest_enabled: bool = False       # segundo assento também exige autorização local
    ps5_psn_1080p_enabled: bool = False       # MEL-0079: PS5 PSN em 1080p30, opt-in local
    ps5_psn_720p_high_enabled: bool = False   # MEL-0083: pede 720p em qualidade alta (10 Mbps)
    ps5_psn_fps60_enabled: bool = False       # MEL-0132: pede 720p a 60 FPS ao PS5 (experimento de bancada; recusa volta a 30)
    ps5_cloud_observation_seconds: float = 60.0
    ps5_cloud_inconclusive_seconds: float = 600.0
    extra: dict = field(default_factory=dict)
    config_path: str | None = field(default=None, repr=False)

    @property
    def chiaki_found(self) -> bool:
        return bool(self.chiaki_path) and Path(self.chiaki_path).is_file()


def load(path: str | os.PathLike | None = None) -> AgentConfig:
    p = Path(path or os.getenv('LOCAPLAY_AGENT_CONFIG') or DEFAULT_PATH)
    if not p.is_file():
        raise ConfigError(f'Arquivo de configuração não encontrado: {p}. Copie config.example.json para config.json e preencha.')
    try:
        raw = json.loads(p.read_text(encoding='utf-8'))
    except json.JSONDecodeError as e:
        raise ConfigError(f'config.json inválido: {e}') from e
    missing = [k for k in ('api_url', 'agent_token', 'api_to_agent_token') if not str(raw.get(k) or '').strip()
               or str(raw.get(k)).startswith('COLE_')]
    if missing:
        raise ConfigError('Preencha em config.json: ' + ', '.join(missing) + ' (tokens em Painel → Agentes e dispositivos → Rotacionar tokens).')
    known = {f for f in AgentConfig.__dataclass_fields__ if f not in ('extra', 'config_path')}
    cfg = AgentConfig(**{k: v for k, v in raw.items() if k in known})
    cfg.extra = {k: v for k, v in raw.items() if k not in known}
    cfg.config_path = str(p.resolve())
    if type(cfg.ps5_congestion_feedback) is not bool:
        raise ConfigError('ps5_congestion_feedback deve ser booleano.')
    if cfg.ps5_congestion_feedback:
        raise ConfigError('ps5_congestion_feedback deve ser configurado por console em consoles.')
    cfg.api_url = cfg.api_url.rstrip('/')
    for name in ('ps5_recovery_ai_enabled', 'ps5_controller_disconnect_trigger_enabled', 'ps5_disconnect_events_enabled', 'ps5_disconnect_capture_enabled', 'ps5_reconnect_reopen_enabled'):
        if type(getattr(cfg, name)) is not bool:
            raise ConfigError(f'{name} deve ser booleano.')
    if cfg.ps5_recovery_ai_enabled and not cfg.ps5_disconnect_events_enabled:
        raise ConfigError('ps5_recovery_ai_enabled exige ps5_disconnect_events_enabled.')
    if cfg.ps5_controller_disconnect_trigger_enabled:
        raise ConfigError('Gatilho isolado de controle ainda não está disponível.')
    if cfg.ps5_disconnect_capture_enabled and not cfg.ps5_disconnect_events_enabled:
        raise ConfigError('ps5_disconnect_capture_enabled exige ps5_disconnect_events_enabled.')
    if type(cfg.exit_reopen_enabled) is not bool:
        raise ConfigError('exit_reopen_enabled deve ser booleano.')
    if type(cfg.console_error_guard_enabled) is not bool:
        raise ConfigError('console_error_guard_enabled deve ser booleano.')
    if type(cfg.perf_summary_enabled) is not bool:
        raise ConfigError('perf_summary_enabled deve ser booleano.')
    if (type(cfg.perf_summary_interval_s) not in (int, float) or not math.isfinite(cfg.perf_summary_interval_s)
            or not 1 <= cfg.perf_summary_interval_s <= 3600):
        raise ConfigError('perf_summary_interval_s deve estar entre 1 e 3600 segundos.')
    if type(cfg.performance_diagnostics_enabled) is not bool:
        raise ConfigError('performance_diagnostics_enabled deve ser booleano.')
    if cfg.performance_diagnostics_dir is not None and (
            not isinstance(cfg.performance_diagnostics_dir, str)
            or not cfg.performance_diagnostics_dir.strip()
            or '\0' in cfg.performance_diagnostics_dir):
        raise ConfigError('performance_diagnostics_dir deve ser um caminho ou null.')
    # Resolve against the actual config file, including LOCAPLAY_AGENT_CONFIG.
    if cfg.performance_diagnostics_enabled and cfg.performance_diagnostics_dir is None:
        cfg.performance_diagnostics_dir = str(p.resolve().parent / 'diagnostics')
    if type(cfg.loop_watchdog_enabled) is not bool:
        raise ConfigError('loop_watchdog_enabled deve ser booleano.')
    if cfg.loop_watchdog_dir is not None and (not isinstance(cfg.loop_watchdog_dir, str)
                                              or not cfg.loop_watchdog_dir.strip() or '\0' in cfg.loop_watchdog_dir):
        raise ConfigError('loop_watchdog_dir deve ser um caminho ou null.')
    if cfg.loop_watchdog_enabled and cfg.loop_watchdog_dir is None:
        cfg.loop_watchdog_dir = str(p.resolve().parent / 'diagnostics')
    if type(cfg.remoteplay_idr_on_loss_enabled) is not bool:
        raise ConfigError('remoteplay_idr_on_loss_enabled deve ser booleano.')
    if type(cfg.remoteplay_fec_enabled) is not bool:
        raise ConfigError('remoteplay_fec_enabled deve ser booleano.')
    if type(cfg.video_diagnostics_enabled) is not bool:
        raise ConfigError('video_diagnostics_enabled deve ser booleano.')
    if type(cfg.control_trace_seconds) is not int or not 1 <= cfg.control_trace_seconds <= 600:
        raise ConfigError('control_trace_seconds deve ser inteiro entre 1 e 600.')
    if type(cfg.control_trace_enabled) is not bool:
        raise ConfigError('control_trace_enabled deve ser booleano.')
    if type(cfg.video_fps_adaptive_enabled) is not bool:
        raise ConfigError('video_fps_adaptive_enabled deve ser booleano.')
    if type(cfg.video_frame_driven_enabled) is not bool:
        raise ConfigError('video_frame_driven_enabled deve ser booleano.')
    if type(cfg.android_disable_n12_auto_video) is not bool:
        raise ConfigError('android_disable_n12_auto_video deve ser booleano.')
    if type(cfg.video_h264_passthrough_tolerant_enabled) is not bool:
        raise ConfigError('video_h264_passthrough_tolerant_enabled deve ser booleano.')
    value = cfg.video_h264_passthrough_low_seconds
    if type(value) not in (int, float) or not math.isfinite(value) or value < 3:
        raise ConfigError('video_h264_passthrough_low_seconds deve ser finito e >= 3.')
    if type(cfg.n8_remb_ramp_enabled) is not bool:
        raise ConfigError('n8_remb_ramp_enabled deve ser booleano.')
    for name, maximum in (('n8_remb_grace_seconds', 60), ('n8_remb_growth_seconds', 30)):
        value = getattr(cfg, name)
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 < value <= maximum:
            raise ConfigError(f'{name} deve ser finito e estar em (0, {maximum}].')
    if type(cfg.ps5_psn_native_enabled) is not bool:
        raise ConfigError('ps5_psn_native_enabled deve ser booleano.')
    if type(cfg.mel0049_gate_enabled) is not bool:
        raise ConfigError('mel0049_gate_enabled deve ser booleano.')
    if type(cfg.mel0049_guest_enabled) is not bool:
        raise ConfigError('mel0049_guest_enabled deve ser booleano.')
    if type(cfg.ps5_psn_720p_high_enabled) is not bool:
        raise ConfigError('ps5_psn_720p_high_enabled deve ser booleano.')
    if type(cfg.ps5_psn_fps60_enabled) is not bool:
        raise ConfigError('ps5_psn_fps60_enabled deve ser booleano.')
    if type(cfg.ps5_psn_1080p_enabled) is not bool:
        raise ConfigError('ps5_psn_1080p_enabled deve ser booleano.')
    if type(cfg.screen_guard_enabled) is not bool:
        raise ConfigError('screen_guard_enabled deve ser booleano.')
    if type(cfg.ps5_app_presence_enabled) is not bool:
        raise ConfigError('ps5_app_presence_enabled deve ser booleano.')
    if type(cfg.ps5_cloud_launch_enabled) is not bool:
        raise ConfigError('ps5_cloud_launch_enabled deve ser booleano.')
    if type(cfg.ps4_direct_launch_enabled) is not bool:
        raise ConfigError('ps4_direct_launch_enabled deve ser booleano.')
    for name, minimum in (('ps5_cloud_observation_seconds', 60), ('ps5_cloud_inconclusive_seconds', 1)):
        value = getattr(cfg, name)
        if type(value) not in (int, float) or not math.isfinite(value) or value < minimum:
            raise ConfigError(f'{name} deve ser um número finito >= {minimum}.')
    if (type(cfg.ps5_screen_timeout_seconds) not in (int, float)
            or not math.isfinite(cfg.ps5_screen_timeout_seconds) or cfg.ps5_screen_timeout_seconds <= 0):
        raise ConfigError('ps5_screen_timeout_seconds deve ser um número finito maior que zero.')
    if cfg.video_h264_hardware not in (None, 'nvenc', 'qsv'):
        raise ConfigError('video_h264_hardware deve ser null, nvenc ou qsv.')
    if type(cfg.video_h264_fallback_limit) is not int or cfg.video_h264_fallback_limit < 1:
        raise ConfigError('video_h264_fallback_limit deve ser inteiro >= 1.')
    if cfg.video_h264_preset not in (None, 'medium', 'veryfast', 'superfast', 'ultrafast'):
        raise ConfigError('video_h264_preset deve ser null, medium, veryfast, superfast ou ultrafast.')
    if not (1 <= int(cfg.listen_port) <= 65535):
        raise ConfigError('listen_port inválida.')
    if int(cfg.heartbeat_seconds) < 5:
        raise ConfigError('heartbeat_seconds deve ser >= 5.')
    if not isinstance(cfg.consoles, dict) or not all(isinstance(v, dict) for v in cfg.consoles.values()):
        raise ConfigError('"consoles" deve ser um objeto: {"PS4-118": {"nickname": ..., "regist_key": ...}}.')
    for name, c in cfg.consoles.items():
        if type(c.get('ps5_congestion_feedback', False)) is not bool:
            raise ConfigError(f'consoles.{name}.ps5_congestion_feedback deve ser booleano.')
        if type(c.get('sender_perf_counter_enabled', False)) is not bool:
            raise ConfigError(f'consoles.{name}.sender_perf_counter_enabled deve ser booleano.')
        if type(c.get('controls_robust_enabled', False)) is not bool:
            raise ConfigError(f'consoles.{name}.controls_robust_enabled deve ser booleano.')
        from .video_quality import QualityExperiment
        try:
            QualityExperiment.from_local(c.get('video_quality_experiment'))
        except ValueError as error:
            raise ConfigError(f'consoles.{name}: {error}') from error
        duid = c.get('ps5_cloud_duid', '')
        if not isinstance(duid, str) or (duid and (len(duid) > 256 or not all(
                ch.isascii() and (ch.isalnum() or ch in '_-') for ch in duid))):
            raise ConfigError(f'consoles.{name}.ps5_cloud_duid inválido.')
        key = str(c.get('regist_key') or '').strip().lower()
        if key and (len(key) > 16 or any(ch not in '0123456789abcdef' for ch in key)):
            raise ConfigError(f'consoles.{name}.regist_key inválida (texto hexadecimal, ex.: 2ebf539d).')
        pc = str(c.get('passcode') or '')
        if pc and not (len(pc) == 4 and pc.isdigit()):
            raise ConfigError(f'consoles.{name}.passcode deve ter 4 dígitos.')
    return cfg
