export type VideoQualityAlert = {
  code: string;
  severity: 'warn' | 'error' | 'info';
  message: string;
};

export type ConsoleRequestConfig = {
  resolution?: string | null;
  fps?: number | null;
  quality?: string | null;
  bitrate_kbps?: number | null;
  codec?: string | null;
};

export type PlayerWebRtcConfig = {
  codec?: string | null;
  encoder?: string | null;
  hardware?: string | null;
  preset?: string | null;
  prefer_h264?: boolean | null;
  passthrough?: boolean | null;
  fps_adaptive?: boolean | null;
  agent_max_kbps?: number | null;
  panel_max_kbps?: number | null;
};

export type EffectiveVideoQuality = {
  codec?: string | null;
  profile_level?: string | null;
  encoder?: string | null;
  preset?: string | null;
  resolution?: [number, number] | null;
  fps_received?: number | null;
  fps_sent?: number | null;
  bitrate_target_kbps?: number | null;
  bitrate_effective_kbps?: number | null;
  route_ice?: string | null;
  encoder_recreations_per_min?: number | null;
  encoder_recreations_total?: number | null;
  forced_idrs?: number | null;
  forced_idrs_total?: number | null;
  device_family?: string | null;
  sampled_at?: number | null;
};

export type ConsoleVideoQuality = {
  console_id: string;
  platform_code: string;
  mode: 'effective' | 'configured';
  active_session: boolean;
  active_session_in_panel?: boolean;
  agent_reachable: boolean;
  network_route: string;
  configured: {
    console_request: ConsoleRequestConfig;
    player_webrtc: PlayerWebRtcConfig;
    network_route?: string;
  };
  effective: EffectiveVideoQuality | null;
  alerts: VideoQualityAlert[];
};

export type QualityRow = {
  label: string;
  value: string;
  highlight?: 'warn' | 'ok';
};

export type VideoQualityViewModel = {
  statusLabel: string;
  statusTone: 'live' | 'configured';
  agentNotice: string | null;
  alerts: VideoQualityAlert[];
  consoleHeading: string;
  consoleRows: QualityRow[];
  playerHeading: string;
  playerRows: QualityRow[];
  bitrateExplanation: string;
};

export function isVp8Codec(codec: string | null | undefined): boolean {
  return typeof codec === 'string' && codec.trim().toLowerCase().includes('vp8');
}

export function isNvencEncoder(encoder: string | null | undefined): boolean {
  return typeof encoder === 'string' && encoder.trim().toLowerCase().includes('nvenc');
}

function formatKbps(kbps: number | null | undefined): string {
  if (typeof kbps !== 'number' || !Number.isFinite(kbps) || kbps <= 0) return 'não medido';
  return `${Math.round(kbps).toLocaleString('pt-BR')} kbps`;
}

function formatCodecName(codec: string | null | undefined, profile?: string | null): string {
  if (!codec) return 'não disponível';
  const clean = codec.replace(/^video\//i, '').toUpperCase() === 'H264' ? 'H.264' : codec.replace(/^video\//i, '');
  return profile ? `${clean} (${profile})` : clean;
}

function formatRouteCode(route: string | null | undefined): string {
  if (route === 'internet_psn') return 'PSN (internet)';
  if (route === 'lan') return 'Rede local (LAN)';
  if (route === 'internet_port_forward') return 'Internet (portas)';
  return route || 'não informada';
}

function formatIceRoute(route: string | null | undefined): string {
  if (route === 'direto') return 'Direto (P2P)';
  if (route === 'turn') return 'TURN (relay)';
  return 'aguardando ICE';
}

function formatQualityTier(quality: string | null | undefined): string {
  if (quality === 'very_high') return 'muito alta';
  if (quality === 'high') return 'alta';
  if (quality === 'medium') return 'média';
  if (quality === 'low') return 'baixa';
  return quality || '';
}

export function deriveVideoQualityAlerts(data: ConsoleVideoQuality): VideoQualityAlert[] {
  if (Array.isArray(data.alerts) && data.alerts.length > 0) return data.alerts;
  const alerts: VideoQualityAlert[] = [];
  if (data.active_session && data.effective) {
    if (isVp8Codec(data.effective.codec)) {
      alerts.push({
        code: 'codec_vp8',
        severity: 'warn',
        message: 'Sessão ativa transmitindo em VP8 em vez de H.264 — a nitidez cai e o uso de CPU aumenta.',
      });
    }
    const enc = data.effective.encoder;
    if (enc && enc.toLowerCase() !== 'passthrough' && !isNvencEncoder(enc)) {
      alerts.push({
        code: 'encoder_not_nvenc',
        severity: 'warn',
        message: `Sessão ativa usando encoder "${enc}" em vez de NVENC (GPU) — verifique a configuração do agente.`,
      });
    }
    return alerts;
  }
  const p = data.configured?.player_webrtc;
  if (!p) return alerts;
  if (isVp8Codec(p.codec)) {
    alerts.push({
      code: 'codec_vp8_configured',
      severity: 'warn',
      message: 'Configuração do agente resulta em codec VP8 (prefer_h264 desligado ou sem suporte H.264 para esta taxa).',
    });
  }
  if (p.encoder && p.encoder.toLowerCase() !== 'passthrough' && !isNvencEncoder(p.encoder) && p.hardware !== 'nvenc') {
    alerts.push({
      code: 'encoder_not_nvenc_configured',
      severity: 'warn',
      message: `Agente configurado sem NVENC (encoder previsto: ${p.encoder}). Em reinstalações, confirme video_h264_hardware="nvenc".`,
    });
  }
  return alerts;
}

export function buildVideoQualityView(
  data: ConsoleVideoQuality,
  options?: { scope?: 'admin' | 'owner' },
): VideoQualityViewModel {
  const scope = options?.scope ?? 'admin';
  const bitrateExplanation = 'O pedido ao PS5 define o vídeo do console para o agente; o limite do painel é o teto enviado ao jogador.';
  const req = data.configured.console_request;
  const pCfg = data.configured.player_webrtc;
  const tier = formatQualityTier(req.quality);
  const reqBitrate = req.bitrate_kbps
    ? `${formatKbps(req.bitrate_kbps)}${tier ? ` (${tier})` : ''}`
    : 'padrão do agente';

  const consoleRows: QualityRow[] = [
    {
      label: 'Resolução e FPS',
      value: `${req.resolution || '720p'} · ${req.fps ?? 30} fps`,
    },
    { label: 'Pedido ao PS5 (console para o agente)', value: reqBitrate },
    { label: 'Codec de origem', value: formatCodecName(req.codec || 'H.264') },
    { label: 'Rota do console', value: formatRouteCode(data.network_route) },
  ];

  const alerts = deriveVideoQualityAlerts(data);
  const agentNotice = !data.agent_reachable
    ? 'Agente indisponível ou sem suporte à consulta — exibindo apenas o que está configurado no painel.'
    : null;

  if (data.active_session && data.effective) {
    const eff = data.effective;
    const resStr = Array.isArray(eff.resolution) && eff.resolution.length === 2 && eff.resolution[0] > 0
      ? `${eff.resolution[0]}×${eff.resolution[1]}`
      : 'aguardando quadro';
    const fpsParts = [
      typeof eff.fps_sent === 'number' ? `${eff.fps_sent} fps enviados` : null,
      typeof eff.fps_received === 'number' ? `${eff.fps_received} fps recebidos` : null,
    ].filter(Boolean);
    const bitrateValue = typeof eff.bitrate_effective_kbps === 'number'
      ? `${formatKbps(eff.bitrate_effective_kbps)}${eff.bitrate_target_kbps ? ` (alvo ${formatKbps(eff.bitrate_target_kbps)})` : ''}`
      : eff.bitrate_target_kbps
        ? `aguardando janela (alvo ${formatKbps(eff.bitrate_target_kbps)})`
        : 'aguardando primeira janela (10 s)';
    const encWarn = Boolean(eff.encoder && eff.encoder.toLowerCase() !== 'passthrough' && !isNvencEncoder(eff.encoder));
    const codecWarn = isVp8Codec(eff.codec);

    const playerRows: QualityRow[] = [
      {
        label: 'Codec efetivo',
        value: formatCodecName(eff.codec, eff.profile_level),
        highlight: codecWarn ? 'warn' : undefined,
      },
      {
        label: 'Encoder efetivo',
        value: eff.encoder || 'aguardando quadro',
        highlight: encWarn ? 'warn' : (isNvencEncoder(eff.encoder) ? 'ok' : undefined),
      },
      {
        label: 'Resolução e FPS',
        value: fpsParts.length ? `${resStr} · ${fpsParts.join(' / ')}` : resStr,
      },
      { label: 'Bitrate efetivo', value: bitrateValue },
      { label: 'Limite enviado ao jogador', value: formatKbps(pCfg.panel_max_kbps) },
      { label: 'Rota WebRTC', value: formatIceRoute(eff.route_ice) },
    ];

    if (scope === 'admin' && (eff.encoder_recreations_per_min != null || eff.forced_idrs != null)) {
      playerRows.push({
        label: 'Recriações / IDRs',
        value: `${eff.encoder_recreations_per_min ?? 0}/min · IDRs na janela: ${eff.forced_idrs ?? 0}`,
      });
    }

    return {
      statusLabel: 'Sessão ativa · medido agora',
      statusTone: 'live',
      agentNotice,
      alerts,
      consoleHeading: 'Pedido ao console (console → agente)',
      consoleRows,
      playerHeading: 'Efetivo ao jogador (agente → navegador)',
      playerRows,
      bitrateExplanation,
    };
  }

  const encCfgWarn = Boolean(pCfg.encoder && pCfg.encoder.toLowerCase() !== 'passthrough' && !isNvencEncoder(pCfg.encoder) && pCfg.hardware !== 'nvenc');
  const codecCfgWarn = isVp8Codec(pCfg.codec);

  const playerRows: QualityRow[] = [
    {
      label: 'Codec configurado',
      value: pCfg.codec ? formatCodecName(pCfg.codec) : 'depende do agente',
      highlight: codecCfgWarn ? 'warn' : undefined,
    },
    {
      label: 'Encoder configurado',
      value: pCfg.encoder || 'depende do agente',
      highlight: encCfgWarn ? 'warn' : (isNvencEncoder(pCfg.encoder) ? 'ok' : undefined),
    },
    {
      label: 'Limite enviado ao jogador',
      value: `${formatKbps(pCfg.panel_max_kbps)} (painel)`,
    },
    {
      label: 'FPS adaptativo',
      value: pCfg.fps_adaptive === true ? 'Ligado (30/60 fps)' : pCfg.fps_adaptive === false ? 'Desligado' : 'depende do agente',
    },
    {
      label: 'Rota WebRTC',
      value: 'Medida somente em sessão ativa',
    },
  ];

  return {
    statusLabel: 'Configurado · sem sessão ativa',
    statusTone: 'configured',
    agentNotice,
    alerts,
    consoleHeading: 'Pedido configurado ao console',
    consoleRows,
    playerHeading: 'Saída configurada ao jogador',
    playerRows,
    bitrateExplanation,
  };
}
