export type ConnectionBannerText = {
  title: string;
  body: string;
};

export type VideoOverlayText = {
  title: string;
  body: string;
};

export type FailureOrigin = 'service' | 'player_network' | 'unknown';

export type RetryableVideoFailureCause =
  | 'controle_caiu'
  | 'conexao_falhou'
  | 'timeout_sinalizacao'
  | 'timeout_primeiro_quadro'
  | 'erro_sinalizacao';

export type VideoFailureCause =
  | RetryableVideoFailureCause
  | 'capacidade_esgotada'
  | 'acesso_encerrado';

function formatSeconds(seconds: number): string {
  const value = Math.max(0, Math.round(seconds));
  return value === 1 ? '1 segundo' : `${value} segundos`;
}

/**
 * Calcula quantos segundos restam até o prazo de reconexão.
 * Retorna null quando não há prazo ou quando a data é inválida.
 */
export function reconnectSecondsLeft(deadline: string | null | undefined, nowMs: number): number | null {
  if (!deadline) return null;
  const deadlineMs = Date.parse(deadline);
  if (!Number.isFinite(deadlineMs)) return null;
  return Math.max(0, Math.ceil((deadlineMs - nowMs) / 1000));
}

/**
 * Classifica a origem da falha usando apenas sinais já disponíveis no navegador e na API.
 * Offline explícito do jogador tem prioridade; serviço só é atribuído mediante resposta explícita 5xx/código do servidor.
 */
export function inferVideoFailureOrigin(opts: {
  cause: RetryableVideoFailureCause;
  online?: boolean;
  httpStatus?: number;
  errorCode?: string;
  consoleReconnecting?: boolean;
}): FailureOrigin {
  if (opts.online === false) return 'player_network';
  if (
    opts.errorCode === 'agent_restart_pending'
    || opts.errorCode === 'video_unavailable'
    || opts.errorCode === 'n12_capacidade_host'
  ) {
    return 'service';
  }
  if (typeof opts.httpStatus === 'number' && opts.httpStatus >= 500) return 'service';
  return 'unknown';
}

function failureLead(cause: RetryableVideoFailureCause, origin: FailureOrigin): string {
  if (origin === 'player_network') {
    if (cause === 'conexao_falhou' || cause === 'controle_caiu') {
      return 'Seu aparelho perdeu a conexão com a internet.';
    }
    return 'Seu aparelho está sem conexão com a internet.';
  }
  switch (cause) {
    case 'timeout_sinalizacao':
      return 'A conexão demorou demais para responder.';
    case 'timeout_primeiro_quadro':
      return 'A imagem do console não apareceu a tempo.';
    case 'conexao_falhou':
      return 'A conexão com a imagem do console caiu.';
    case 'controle_caiu':
      return 'A conexão dos controles caiu.';
    case 'erro_sinalizacao':
    default:
      return 'Não conseguimos ligar a imagem do console agora.';
  }
}

/**
 * Texto exibido após esgotar as tentativas automáticas de reconexão do vídeo.
 * Nunca sugere Wi-Fi/VPN/economia de dados quando a falha é do serviço ou sem sinal explícito da rede do jogador.
 */
export function videoRetryExhaustedText(opts: {
  cause: RetryableVideoFailureCause;
  origin: FailureOrigin;
  maxAttempts: number;
}): string {
  const lead = failureLead(opts.cause, opts.origin);
  if (opts.origin === 'player_network') {
    return `${lead} Limite de ${opts.maxAttempts} tentativas atingido. Confira sua internet, tente uma rede Wi-Fi estável e desligue a VPN ou a economia de dados. Depois, toque em Tentar de novo. Se continuar, procure o Suporte.`;
  }
  if (opts.origin === 'service') {
    return `${lead} Limite de ${opts.maxAttempts} tentativas atingido. O serviço do console está instável no momento. Aguarde um instante e toque em Tentar de novo. Se continuar, fale com o Suporte.`;
  }
  return `${lead} Limite de ${opts.maxAttempts} tentativas atingido. Aguarde um instante e toque em Tentar de novo. Se continuar, fale com o Suporte.`;
}

/**
 * Texto do aviso no topo da tela de jogo durante espera/reconexão de vídeo.
 * Separa primeira conexão (sem queda nem contagem) de queda real após vídeo já exibido.
 */
export function connectionBannerText(opts: {
  hadVideo: boolean;
  reopeningGame?: boolean;
  reconnectSeconds?: number | null;
}): ConnectionBannerText {
  if (!opts.hadVideo) {
    return {
      title: 'Conectando ao console',
      body: 'Aguarde o vídeo iniciar.',
    };
  }
  const hasTime = typeof opts.reconnectSeconds === 'number' && opts.reconnectSeconds > 0;
  return {
    title: opts.reopeningGame ? 'Reabrindo o jogo contratado' : 'Reconectando ao console',
    body: hasTime
      ? `Estamos tentando recuperar a conexão por mais ${formatSeconds(opts.reconnectSeconds!)}. Os controles estão pausados. O tempo perdido será acrescentado à sessão ou ficará disponível para remarcar ou estornar.`
      : 'Estamos tentando recuperar a conexão com o console. Os controles estão pausados. O tempo perdido será acrescentado à sessão ou ficará disponível para remarcar ou estornar.',
  };
}

/**
 * Texto do quadro de vídeo quando pausado ou em nova tentativa de conexão.
 */
export function videoOverlayText(opts: {
  mode: 'paused' | 'retrying' | 'recovering';
  hadVideo: boolean;
  reconnectSeconds?: number | null;
  reconnecting?: boolean;
  attempt?: number;
  maxAttempts?: number;
  origin?: FailureOrigin;
}): VideoOverlayText {
  const hasTime = typeof opts.reconnectSeconds === 'number' && opts.reconnectSeconds > 0;
  if (opts.mode === 'paused') {
    const isReconnecting = opts.reconnecting ?? (opts.reconnectSeconds !== undefined);
    if (!isReconnecting) {
      return {
        title: 'Vídeo e controles pausados',
        body: 'A sessão está em outra aba ou aparelho.',
      };
    }
    if (!opts.hadVideo) {
      return {
        title: 'Conectando ao console…',
        body: 'Aguarde o vídeo iniciar.',
      };
    }
    return {
      title: 'Reconectando ao console',
      body: hasTime
        ? `Tentaremos reconectar por mais ${formatSeconds(opts.reconnectSeconds!)}. Os controles estão pausados.`
        : 'Estamos tentando reconectar ao console. Os controles estão pausados.',
    };
  }
  if (opts.mode === 'recovering') {
    return {
      title: 'O serviço de vídeo está se recuperando…',
      body: hasTime
        ? `Estamos tentando voltar sozinhos por mais ${formatSeconds(opts.reconnectSeconds!)}. Se a imagem não voltar em alguns minutos, fale com o Suporte pelo botão Suporte.`
        : 'Estamos tentando de novo sozinhos. Se a imagem não voltar em alguns minutos, fale com o Suporte pelo botão Suporte.',
    };
  }
  const attempt = opts.attempt ?? 1;
  const maxAttempts = opts.maxAttempts ?? 8;
  if (opts.origin === 'player_network') {
    return {
      title: 'Sem conexão com a internet…',
      body: hasTime
        ? `Seu aparelho parece estar sem internet. Confira o Wi-Fi ou os dados móveis enquanto tentamos reconectar por mais ${formatSeconds(opts.reconnectSeconds!)} (tentativa ${attempt} de ${maxAttempts}).`
        : `Seu aparelho parece estar sem internet. Confira o Wi-Fi ou os dados móveis enquanto tentamos reconectar (tentativa ${attempt} de ${maxAttempts}).`,
    };
  }
  if (!opts.hadVideo) {
    return {
      title: 'Conectando ao console…',
      body: 'Aguarde o vídeo iniciar.',
    };
  }
  if (opts.origin === 'service') {
    return {
      title: 'Reconectando ao console…',
      body: hasTime
        ? `O serviço do console está instável no momento e já estamos tentando trazer a imagem de volta por mais ${formatSeconds(opts.reconnectSeconds!)} (tentativa ${attempt} de ${maxAttempts}). Seu tempo e o controle continuam garantidos.`
        : `O serviço do console está instável no momento e já estamos tentando trazer a imagem de volta. Seu tempo e o controle continuam garantidos. (tentativa ${attempt} de ${maxAttempts})`,
    };
  }
  return {
    title: 'Reconectando ao console…',
    body: hasTime
      ? `A imagem caiu por um instante e já estamos trazendo de volta. Tentaremos por mais ${formatSeconds(opts.reconnectSeconds!)} (tentativa ${attempt} de ${maxAttempts}). Seu tempo e o controle continuam garantidos.`
      : `A imagem caiu por um instante e já estamos trazendo de volta. Seu tempo e o controle continuam garantidos. (tentativa ${attempt} de ${maxAttempts})`,
  };
}

/** Aviso ao jogador enquanto a tela não foi confirmada após a queda. */
export function screenRecoveryText(state?: string | null): string | null {
  if (!state || state === 'confirmed') return null;
  if (state === 'released') return 'Não conseguimos confirmar a tela. O controle foi liberado; fale com o suporte se precisar de ajuda.';
  if (state === 'failed') return 'Não conseguimos confirmar a tela. Fale com o suporte se o controle não responder.';
  if (state === 'reopening') return 'Estamos reabrindo seu jogo. O controle continua pausado até confirmarmos a imagem.';
  return 'Estamos conferindo a tela do console. O controle continua pausado até confirmarmos o jogo.';
}

/** O agente desiste da verificação em 120 s; o site espera um pouco mais e descobre o vídeo de qualquer forma. */
export const SCREEN_COVER_MAX_MS = 135_000;

/** Cobre o vídeo só enquanto há verificação em andamento e o prazo do site não acabou. */
export function screenCoverActive(state: string | null | undefined, expired: boolean): boolean {
  return !expired && (state === 'checking' || state === 'reopening');
}

/** Depois que a conexão volta, quanto esperar por um sinal de conferência antes de mostrar o vídeo. */
export const SCREEN_COVER_NO_CHECK_MS = 15_000;

export type ScreenLatch = { sawCheck: boolean } | null;

/** A queda já cobre o vídeo do PS5: não depende de o estado da conferência chegar antes da imagem. */
export function nextScreenLatch(previous: ScreenLatch, now: {
  platform?: string; connection?: string; screen?: string | null; hadVideo?: boolean;
}): ScreenLatch {
  if (now.screen === 'confirmed' || now.screen === 'failed' || now.screen === 'released') return null;
  if (now.screen === 'checking' || now.screen === 'reopening') return previous?.sawCheck ? previous : { sawCheck: true };
  if (now.platform === 'PS5' && now.connection === 'reconnecting' && now.hadVideo) return previous ?? { sawCheck: false };
  return previous;
}
