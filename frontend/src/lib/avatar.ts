import {
  AVATAR_PAYLOAD_TOO_LARGE_MESSAGE,
  ApiError,
  api,
  looksLikeGatewayPayloadTooLarge,
  safeErrorMessage,
} from './api';

export const AVATAR_MAX_BYTES = 2 * 1024 * 1024;
export const AVATAR_ALLOWED_TYPES = new Set(['image/png', 'image/jpeg', 'image/webp']);
export const AVATAR_TOO_LARGE_MESSAGE = AVATAR_PAYLOAD_TOO_LARGE_MESSAGE;
export const AVATAR_INVALID_TYPE_MESSAGE = 'Envie uma imagem PNG, JPEG ou WebP.';
export const AVATAR_FALLBACK_ERROR_MESSAGE = 'Não foi possível atualizar o avatar. Tente novamente.';
export const AVATAR_REMOVE_FALLBACK_ERROR_MESSAGE = 'Não foi possível remover a foto de perfil. Tente novamente.';

const AVATAR_EXTENSION_RE = /\.(?:png|jpe?g|webp)$/i;

export type AvatarFileLike = {
  name: string;
  size: number;
  type: string;
};

/** Valida tipo e limite exato de 2 MiB no cliente antes de enviar o arquivo ao gateway/API. */
export function validateAvatarFile(file: AvatarFileLike): string | null {
  const mime = (file.type || '').trim().toLowerCase();
  if (mime) {
    if (!AVATAR_ALLOWED_TYPES.has(mime)) return AVATAR_INVALID_TYPE_MESSAGE;
  } else if (!AVATAR_EXTENSION_RE.test(file.name || '')) {
    return AVATAR_INVALID_TYPE_MESSAGE;
  }
  if (!Number.isFinite(file.size) || file.size < 0 || file.size > AVATAR_MAX_BYTES) {
    return AVATAR_TOO_LARGE_MESSAGE;
  }
  return null;
}

/** Traduz falhas de upload (413, payload não JSON, rede ou API) sem expor detalhes internos. */
export function avatarUploadErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 413 || error.code === 'payload_too_large' || error.code === 'file_too_large') {
      return AVATAR_TOO_LARGE_MESSAGE;
    }
    return safeErrorMessage(error, AVATAR_FALLBACK_ERROR_MESSAGE);
  }
  const raw = error && typeof error === 'object' && 'message' in error && typeof (error as { message?: unknown }).message === 'string'
    ? (error as { message: string }).message
    : '';
  if (raw && looksLikeGatewayPayloadTooLarge(raw)) {
    return AVATAR_TOO_LARGE_MESSAGE;
  }
  return safeErrorMessage(error, AVATAR_FALLBACK_ERROR_MESSAGE);
}

/** Envia o novo avatar somente após validação local de formato e tamanho. */
export async function uploadAvatarFile(file: File): Promise<{ avatar_url?: string }> {
  const validationError = validateAvatarFile(file);
  if (validationError) {
    throw new ApiError(400, { code: 'invalid_avatar_client', detail: validationError });
  }
  const fd = new FormData();
  fd.append('file', file);
  return api<{ avatar_url?: string }>('/me/avatar', { method: 'POST', body: fd });
}

/** Traduz falhas de remoção de avatar sem expor detalhes internos. */
export function avatarRemoveErrorMessage(error: unknown): string {
  return safeErrorMessage(error, AVATAR_REMOVE_FALLBACK_ERROR_MESSAGE);
}

/** Remove o avatar atual e impede reimportação automática em logins futuros com Google. */
export async function removeAvatarFile(): Promise<{ avatar_url: null }> {
  return api<{ avatar_url: null }>('/me/avatar', { method: 'DELETE' });
}
