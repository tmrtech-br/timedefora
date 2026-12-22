/**
 * Card 465: metadados e verificação de disponibilidade dos vídeos de passo a passo do vínculo de conta.
 * Os arquivos MP4 ficam em `frontend/public/assets/videos/`.
 * Se um arquivo não existir no servidor, o botão "Ver como fazer" não é exibido.
 */
export type LinkVideoKey = 'sony' | 'app';

export type LinkVideoGuideConfig = {
  key: LinkVideoKey;
  src: string;
  fileName: string;
  stepLabel: string;
  title: string;
  durationSeconds: number;
  durationLabel: string;
  zoomTitle: string;
  videoAriaLabel: string;
  zoomAriaLabel: string;
};

export const LINK_VIDEO_DIR = 'frontend/public/assets/videos';

export const LINK_VIDEO_GUIDES: Record<LinkVideoKey, LinkVideoGuideConfig> = {
  sony: {
    key: 'sony',
    src: '/assets/videos/vinculo-sony.mp4?v=2',
    fileName: 'vinculo-sony.mp4',
    stepLabel: 'Conta Sony',
    title: 'Ver como fazer',
    durationSeconds: 35,
    durationLabel: '35 segundos',
    zoomTitle: 'Passo a passo em vídeo · Conta Sony',
    videoAriaLabel: 'Passo a passo em vídeo: iniciar o login Sony, entrar na conta, copiar o endereço de retorno e colar na tela',
    zoomAriaLabel: 'Passo a passo em vídeo ampliado: vínculo da Conta Sony',
  },
  app: {
    key: 'app',
    src: '/assets/videos/vinculo-app.mp4?v=3',
    fileName: 'vinculo-app.mp4',
    stepLabel: 'PlayStation App',
    title: 'Ver como fazer',
    durationSeconds: 44,
    durationLabel: '44 segundos',
    zoomTitle: 'Passo a passo em vídeo · PlayStation App',
    videoAriaLabel: 'Passo a passo em vídeo: vincular o PlayStation App, obter o código na janela anônima, confirmar a senha e conferir a conta',
    zoomAriaLabel: 'Passo a passo em vídeo ampliado: vínculo do PlayStation App',
  },
};

export function formatVideoDuration(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds <= 0) return '';
  const rounded = Math.max(1, Math.round(seconds));
  if (rounded < 60) return `${rounded} ${rounded === 1 ? 'segundo' : 'segundos'}`;
  const minutes = Math.floor(rounded / 60);
  const rest = rounded % 60;
  return rest > 0 ? `${minutes} min ${rest} s` : `${minutes} min`;
}

export type HeadResponseLike = {
  ok: boolean;
  headers?: { get(name: string): string | null };
};

/** Confirma que a resposta HEAD corresponde a um arquivo de vídeo real e não a uma página 404/HTML ou arquivo vazio. */
export function isVideoHeadResponseAvailable(response: HeadResponseLike): boolean {
  if (!response.ok) return false;
  const contentLength = response.headers?.get('content-length')?.trim();
  if (contentLength === '0') return false;
  const contentType = (response.headers?.get('content-type') ?? '').split(';')[0].trim().toLowerCase();
  return contentType.startsWith('video/') || contentType === 'application/mp4';
}

export async function checkLinkVideoAvailable(
  src: string,
  fetchImpl: typeof fetch = fetch,
  signal?: AbortSignal,
): Promise<boolean> {
  try {
    const response = await fetchImpl(src, { method: 'HEAD', signal });
    return isVideoHeadResponseAvailable(response);
  } catch {
    return false;
  }
}

const availabilityCache = new Map<string, Promise<boolean>>();

export function getCachedLinkVideoAvailable(src: string, fetchImpl: typeof fetch = fetch): Promise<boolean> {
  const existing = availabilityCache.get(src);
  if (existing) return existing;
  const request = (async () => {
    try {
      const response = await fetchImpl(src, { method: 'HEAD' });
      return isVideoHeadResponseAvailable(response);
    } catch {
      availabilityCache.delete(src);
      return false;
    }
  })();
  availabilityCache.set(src, request);
  return request;
}

export function clearLinkVideoAvailabilityCache(): void {
  availabilityCache.clear();
}
