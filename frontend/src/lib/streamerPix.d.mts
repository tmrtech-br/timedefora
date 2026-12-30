import type { PixType } from './pix';

export type StreamerPixResponse = {
  has_pix: boolean;
  pix_masked: string | null;
  pix_key_type: string | null;
  updated_at: string | null;
  same_as_owner_pix?: boolean | null;
};

export type StreamerPixErrorKind =
  | 'mfa'
  | 'mfa_cooldown'
  | 'password_required'
  | 'terms'
  | 'email'
  | 'unlinked'
  | 'validation'
  | 'auth'
  | 'rate_limit'
  | 'error';

export type StreamerPixState = {
  status: 'loading' | 'email_unverified' | 'terms_required' | 'unlinked' | 'error' | 'ready';
  hasPix: boolean;
  maskedDisplay: string | null;
  updatedDateLabel: string | null;
  mfaState: 'ready' | 'needs_setup' | 'needs_verify';
  pill: { tone: string; label: string };
};

export declare const FORTALEZA_TZ: string;
export declare const STREAMER_PIX_TYPE_LABEL: Record<string, string>;
export declare const HISTORICAL_PIX_DATE_LABEL: string;

export declare function streamerPixTypeLabel(keyType: string | null | undefined): string;
export declare function formatStreamerPixDate(iso: string | null | undefined): string | null;
export declare function formatStreamerPixUpdatedLabel(updatedAt: string | null | undefined, hasPix: boolean): string | null;
export declare function formatStreamerPixDisplay(
  pix: { has_pix?: boolean | null; pix_masked?: string | null; pix_key_type?: string | null } | null | undefined,
): string | null;

export declare function buildStreamerPixPayload(input: {
  pixType: PixType;
  pixKey: string;
  hasPassword: boolean;
  currentPassword?: string;
  confirmationCode?: string;
}):
  | { pix_key_type: string; pix_key: string; current_password: string }
  | { pix_key_type: string; pix_key: string; confirmation_code: string };

export declare function classifyStreamerPixError(err: unknown): {
  kind: StreamerPixErrorKind;
  text: string;
  retryAfter?: number;
};

export declare function resolveStreamerPixState(input: {
  loading: boolean;
  data: Partial<StreamerPixResponse> | null | undefined;
  error: unknown;
  archived?: boolean;
  termsPending?: boolean;
  emailVerified?: boolean;
  mfaEnabled?: boolean;
  mfaVerified?: boolean;
}): StreamerPixState;

export declare function computeStreamerOnlySummary(input: {
  pixState: StreamerPixState;
  stripeEnabled: boolean;
  stripeStatus?: 'pending' | 'restricted' | 'active' | null;
  stripeError?: boolean;
}): { kind: 'ok' | 'warn' | 'info'; text: string };
