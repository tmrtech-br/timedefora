export type ConnectionBannerText = {
  title: string;
  body: string;
};

export type VideoOverlayText = {
  title: string;
  body: string;
};

/**
 * Texto do aviso no topo da tela de jogo durante espera/reconexão de vídeo.
 * Separa primeira conexão (sem queda nem contagem) de queda real após vídeo já exibido.
 */
export function connectionBannerText(opts: {
  hadVideo: boolean;
  reopeningGame?: boolean;
  reconnectSeconds: number;
}): ConnectionBannerText {
  if (!opts.hadVideo) {
    return {
      title: 'Conectando ao console',
      body: 'Aguarde o vídeo iniciar.',
    };
  }
  return {
    title: opts.reopeningGame ? 'Reabrindo o jogo contratado' : 'Reconectando ao console',
    body: `Estamos tentando recuperar a conexão por mais ${opts.reconnectSeconds} segundos. Os controles estão pausados. O tempo perdido será acrescentado à sessão ou ficará disponível para remarcar ou estornar.`,
  };
}

/**
 * Texto do quadro de vídeo quando pausado ou em nova tentativa de conexão.
 */
export function videoOverlayText(opts: {
  mode: 'paused' | 'retrying' | 'recovering';
  hadVideo: boolean;
  reconnectSeconds?: number;
  attempt?: number;
  maxAttempts?: number;
}): VideoOverlayText {
  if (opts.mode === 'paused') {
    if (opts.reconnectSeconds === undefined) {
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
      body: `Tentaremos reconectar por mais ${opts.reconnectSeconds} segundos. Os controles estão pausados.`,
    };
  }
  if (opts.mode === 'recovering') {
    return {
      title: 'O serviço de vídeo está se recuperando…',
      body: 'Estamos tentando de novo sozinhos. Se a imagem não voltar em alguns minutos, fale com o Suporte pelo botão Suporte.',
    };
  }
  if (!opts.hadVideo) {
    return {
      title: 'Conectando ao console…',
      body: 'Aguarde o vídeo iniciar.',
    };
  }
  return {
    title: 'Reconectando ao console…',
    body: `A imagem caiu por um instante e já estamos trazendo de volta. Seu tempo e o controle continuam garantidos. (tentativa ${opts.attempt ?? 1} de ${opts.maxAttempts ?? 8})`,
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
