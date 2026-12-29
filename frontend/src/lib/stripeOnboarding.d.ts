import type { NoticeKind } from '@/components/Toaster';

export declare const RESEND_COOLDOWN_SECONDS: number;

export declare function formatCountdown(seconds: number): string;
export declare function extractRetryAfter(err: unknown): number | null;
export declare function stripeToastForError(
  err: unknown,
  context?: 'code' | 'link' | 'sync',
): {
  kind: 'error' | 'warn' | 'info';
  text: string;
  retryAfter?: number;
  codeError?: string;
};
export declare function stripeToastForSync(status: string | null | undefined): {
  kind: 'ok' | 'warn' | 'info';
  text: string;
} | null;
export declare function isSafeStripeRedirect(url: unknown): boolean;
export declare function openStripeRedirect(
  url: string,
  handlers?: {
    assign?: (target: string) => void;
    open?: (target: string, name?: string) => unknown;
  },
): { started: boolean; blocked: boolean; invalid: boolean };

export declare function shouldToastPixSaved(input: {
  stripeEnabled: boolean;
  stripeStatus?: 'pending' | 'restricted' | 'active' | null;
}): boolean;

export declare function shouldShowPayoutSkeleton(input: {
  showPix: boolean;
  destinationLoading: boolean;
  destinationData: unknown;
  destinationError: unknown;
  stripeData: unknown;
  stripeError: unknown;
}): boolean;

export declare function computePayoutSummary(input: {
  showPix: boolean;
  destination?: { kind: 'pix' | 'bank'; masked: string } | null;
  stripeEnabled: boolean;
  stripeStatus?: 'pending' | 'restricted' | 'active' | null;
  pixError?: boolean;
  stripeError?: boolean;
}): { kind: NoticeKind; text: string; primaryStep: 'pix' | 'stripe' | 'none' };
