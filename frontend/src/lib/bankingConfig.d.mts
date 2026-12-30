import type { PixType } from './pix';

export type StripeDetailIconId = 'user' | 'mail' | 'status' | 'created' | 'activated' | 'bank' | 'next_payout';

export type StripeDetailRow = {
  id: string;
  icon: StripeDetailIconId;
  label: string;
  value: string;
};

export type StripeBankSummary = {
  name: string | null;
  last4: string;
};

export declare const OWNER_PIX_CARD_TITLE: string;
export declare const STREAMER_PIX_CARD_TITLE: string;
export declare const SAME_PIX_BADGE_LABEL: string;
export declare const USE_SAME_PIX_BUTTON_LABEL: string;
export declare const STRIPE_STATUS_LABEL: Record<'pending' | 'restricted' | 'active', string>;

export declare function shouldRenderSamePixDialog(input: {
  showPix: boolean;
  isDual: boolean;
  readOnly: boolean;
  samePixOpen: boolean;
  hasStreamerPixState: boolean;
}): boolean;

export declare function resolvePixComparison(
  sameAsOwnerPix: boolean | null | undefined,
): 'same' | 'different' | 'unknown';

export declare function formatClosedOwnerPixSummary(
  destination: { kind?: string | null; masked?: string | null } | null | undefined,
): string | null;

export declare function formatClosedStreamerPixSummary(input: {
  hasPix?: boolean;
  maskedDisplay?: string | null;
  sameAsOwner?: boolean;
}): string | null;

export declare function computeDifferentDestinationsNotice(input: {
  showPix: boolean;
  isDual: boolean;
  ownerPixMasked?: string | null;
  streamerPixMasked?: string | null;
  sameAsOwnerPix?: boolean | null;
  stripeEnabled: boolean;
  stripeStatus?: 'pending' | 'restricted' | 'active' | null;
  stripeBank?: StripeBankSummary | null;
}): string | null;

export declare function buildStripeAccountDetailRows(
  data: {
    status: 'pending' | 'restricted' | 'active';
    name: string | null;
    email: string | null;
    created_at: string | null;
    activated_at: string | null;
    bank: StripeBankSummary | null;
    next_payout_at: string;
  },
  formatDateTime: (iso: string) => string,
): StripeDetailRow[];

export declare function buildOwnerPixPayload(input: {
  pixType: PixType;
  pixKey: string;
  hasPassword: boolean;
  currentPassword?: string;
  confirmationCode?: string;
}):
  | { kind: 'pix'; pix_key_type: string; pix_key: string; current_password: string }
  | { kind: 'pix'; pix_key_type: string; pix_key: string; confirmation_code: string };

export declare function classifyOwnerPixError(err: unknown): {
  kind: 'auth' | 'terms' | 'email' | 'validation' | 'rate_limit' | 'password_required' | 'error';
  text: string;
  retryAfter?: number;
  resync?: boolean;
};
