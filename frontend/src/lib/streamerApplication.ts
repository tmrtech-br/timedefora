// Card 601: opções e validação do formulário de candidatura (o servidor valida de novo).
export const PLATFORMS: [string, string][] = [['twitch', 'Twitch'], ['youtube', 'YouTube'], ['kick', 'Kick'], ['tiktok', 'TikTok'],
  ['instagram', 'Instagram'], ['other', 'Outra']];
export const AUDIENCES: [string, string][] = [['upto_500', 'Até 500 seguidores'], ['500_2k', '500 a 2 mil'], ['2k_10k', '2 mil a 10 mil'],
  ['10k_50k', '10 mil a 50 mil'], ['over_50k', 'Mais de 50 mil']];
export const labelOf = (options: [string, string][], value: string) => options.find(([v]) => v === value)?.[1] ?? value;

export type ChannelPlatformKey = 'twitch' | 'youtube' | 'kick' | 'tiktok' | 'instagram' | 'other';
export type ChannelPlatformInfo = { key: ChannelPlatformKey; label: string | null };

const CHANNEL_DOMAINS: Array<[ChannelPlatformKey, string, string[]]> = [
  ['twitch', 'Twitch', ['twitch.tv']],
  ['youtube', 'YouTube', ['youtube.com', 'youtu.be']],
  ['kick', 'Kick', ['kick.com']],
  ['tiktok', 'TikTok', ['tiktok.com']],
  ['instagram', 'Instagram', ['instagram.com']],
];

/** Identifica a plataforma pelo domínio exato do link do canal (para exibir ícone compatível). */
export function detectChannelPlatform(channelUrl: string): ChannelPlatformInfo {
  const raw = channelUrl.trim();
  if (!raw) return { key: 'other', label: null };
  try {
    const host = new URL(/^https?:\/\//i.test(raw) ? raw : `https://${raw}`).hostname.toLowerCase();
    for (const [key, label, domains] of CHANNEL_DOMAINS) {
      if (domains.some((domain) => host === domain || host.endsWith(`.${domain}`))) {
        return { key, label };
      }
    }
  } catch {
    return { key: 'other', label: null };
  }
  return { key: 'other', label: null };
}

/**
 * Distingue link definitivamente inválido/expirado (`invalid_link`, 410 ou 422)
 * de falhas temporárias (rede, 5xx, 429 ou 404 genérico de rota/gateway) que devem oferecer "Tentar novamente".
 */
export function isDefinitiveInvalidLinkError(cause: unknown): boolean {
  if (!cause || typeof cause !== 'object') return false;
  const candidate = cause as { status?: unknown; code?: unknown };
  if (candidate.code === 'invalid_link') return true;
  return candidate.status === 410 || candidate.status === 422;
}

export type ApplicationForm = {
  name: string; email: string; channel_url: string; platforms: string[]; audience: string; whatsapp: string; message: string;
  accept: boolean; adult: boolean; website: string;
};

export const MAX_PLATFORMS = 4;

/** Nome aceita só letras (com acento), espaço, apóstrofo e hífen. */
export const maskName = (value: string) => value.replace(/[^\p{L}\p{M} '’-]/gu, '').replace(/^[ '’-]+/, '');

export function maskWhatsapp(value: string) {
  const v = value.replace(/\D/g, '').slice(0, 11);
  if (v.length > 6) return `(${v.slice(0, 2)}) ${v.slice(2, v.length - 4)}-${v.slice(-4)}`;
  return v.length > 2 ? `(${v.slice(0, 2)}) ${v.slice(2)}` : v;
}

export function applicationErrors(f: ApplicationForm) {
  const e: Partial<Record<keyof ApplicationForm, string>> = {};
  if (f.name.trim().length < 2 || maskName(f.name) !== f.name) e.name = 'Informe seu nome, só com letras (2 a 60 caracteres).';
  if (!/^[^@\s<>,;"]+@[^@\s<>,;"]+\.[^@\s<>,;"]{2,}$/.test(f.email.trim())) e.email = 'Informe um e-mail válido, como nome@provedor.com.';
  if (!/^(https?:\/\/)?[a-z0-9-]+(\.[a-z0-9-]+)+\/[^\s<>"'\\]+$/i.test(f.channel_url.trim())) e.channel_url = 'Cole o endereço do seu canal, como twitch.tv/seunome.';
  if (!f.platforms.some(Boolean)) e.platforms = 'Escolha ao menos uma plataforma.';
  else if (f.platforms.some((p) => !p)) e.platforms = 'Escolha a plataforma ou remova a linha vazia.';
  if (!f.audience) e.audience = 'Escolha o tamanho da audiência.';
  const digits = f.whatsapp.replace(/\D/g, '');
  if (digits && (digits.length < 10 || digits.length > 11)) e.whatsapp = 'WhatsApp com DDD, 10 ou 11 números. Ou deixe em branco.';
  if (!f.adult) e.adult = 'A candidatura é só para quem tem 18 anos ou mais.';
  if (!f.accept) e.accept = 'Para enviar, é preciso concordar com os Termos do Streamer.';
  return e;
}

/** Desafio anti-robô do servidor: acha o número cujo SHA-256 (com o token) começa com `bits` zeros. */
export async function solveChallenge(token: string, bits: number) {
  const encoder = new TextEncoder();
  for (let n = 0; ; n += 1) {
    const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', encoder.encode(`${token}:${n}`)));
    let zeros = 0;
    for (const byte of digest) {
      if (byte === 0) { zeros += 8; continue; }
      zeros += Math.clz32(byte) - 24;
      break;
    }
    if (zeros >= bits) return String(n);
  }
}
