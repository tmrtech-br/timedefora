import type { PdfTable } from './reportPdf';
import type {
  OriginKey,
  PeriodPreset,
  PortalProfile,
  PortalTabId,
  SaleSituation,
  StreamerPayoutItem,
  StreamerSaleItem,
  StreamerSummary,
} from './streamerPortalTypes';

export type {
  OriginKey,
  OriginTotals,
  PeriodPreset,
  PortalProfile,
  PortalTabId,
  SaleSituation,
  StreamerPayoutItem,
  StreamerPayoutsPage,
  StreamerSaleItem,
  StreamerSalesPage,
  StreamerSummary,
} from './streamerPortalTypes';

export declare const ORIGINS: readonly OriginKey[];
export declare const ORIGIN_LABEL: Record<OriginKey, string>;
export declare const SALE_STATUS_META: Record<SaleSituation, { label: string; pill: string; color: string }>;

export declare function resolvePortalProfile(input: {
  roles?: string[];
  isStreamer?: boolean;
  staff?: boolean;
  superadmin?: boolean;
}): PortalProfile;

export declare function portalMenuItems(profile: 'owner' | 'streamer' | 'dual'): { id: PortalTabId; label: string }[];

export declare function termMenuItems(input: {
  owner?: boolean;
  streamer?: boolean;
  pending?: { owner?: boolean; streamer?: boolean };
}): { id: 'termo-streamer' | 'termo-proprietario'; label: string; role: 'owner' | 'streamer'; pending: boolean }[];

export declare function shownTab<T extends string>(tab: T, termItems: { id: string }[], hasRetained: boolean): T | 'dashboard';

export declare function isRetainedData(data: unknown): boolean;

export declare function visibleMenuItems<T extends { id: string }>(items: T[], hasRetained: boolean): T[];

export declare function sidebarPortalEntry(input: {
  roles?: string[];
  isStreamer?: boolean;
  staff?: boolean;
  superadmin?: boolean;
  streamerPending?: boolean;
}): { href: string; label: string; kind: 'owner' | 'streamer' | 'dual' | 'cta'; also?: string[] } | null;

export declare function fortalezaIsoDate(date?: Date): string;
export declare function shiftIsoDate(iso: string, days: number): string;
export declare function resolvePeriodDates(
  preset: PeriodPreset,
  now?: Date,
  customDe?: string,
  customAte?: string,
): { de: string; ate: string };

export declare function originHasData(summary: StreamerSummary | null | undefined, origin: OriginKey): boolean;
export declare function availableOrigins(
  summary: StreamerSummary | null | undefined,
  extraSummary?: StreamerSummary | null | undefined,
): OriginKey[];
export declare function pickDefaultOrigin(
  summary: StreamerSummary | null | undefined,
  current?: OriginKey | null,
  extraSummary?: StreamerSummary | null | undefined,
): OriginKey;

export declare function buildDailySeries(
  porDia: StreamerSummary['por_dia'] | undefined,
  origin: OriginKey,
  de?: string,
  ate?: string,
): { day: string; quantidade: number; centavos: number }[];

export declare function buildEarningsSeries(
  summary: StreamerSummary | null | undefined,
  origin: OriginKey,
  de?: string,
  ate?: string,
): {
  mode: 'daily' | 'monthly';
  points: { key: string; label: string; fullLabel: string; quantidade: number; centavos: number }[];
};

export declare function groupByStatus(
  porSituacao: StreamerSummary['por_situacao'] | undefined,
  origin: OriginKey,
): { key: SaleSituation; label: string; value: number; cents: number; color: string }[];

export declare function groupByGame(
  porJogo: StreamerSummary['por_jogo'] | undefined,
  origin: OriginKey,
): { label: string; value: number; quantidade: number }[];

export declare function hasAnyHeldForStripeWarning(
  summary: StreamerSummary | null | undefined,
  stripe: { enabled?: boolean; status?: string | null } | null | undefined,
): boolean;

export declare function formatCommissionPercent(bps: number | null | undefined): string;
export declare function pixKeyTypeLabel(keyType: string | null | undefined): string;
export declare function formatBrl(cents: number | null | undefined): string;
export declare function formatSaleDate(iso: string | null | undefined): string;
export declare function formatPayoutDate(
  iso: string | null | undefined,
  tipo: 'pix' | 'stripe',
  formatDateTime: (iso?: string | null) => string,
  dataPix?: string | null,
): string;

export declare function debtNotice(
  summary: StreamerSummary | null | undefined,
  origin: OriginKey,
): {
  origin: OriginKey;
  originLabel: string;
  cents: number;
  shared: boolean;
  nextBatchOffset: boolean;
  amountLabel: string;
  title: string;
  detail: string;
} | null;

export declare function formatExportError(
  err: unknown,
  kind?: 'PDF' | 'CSV',
): {
  kind: 'warn' | 'error';
  text: string;
  retryAfter: number | null;
};

export declare function payoutOffsetDisplay(row: Pick<StreamerPayoutItem, 'enviado_centavos' | 'abatido_centavos' | 'liquido_transferencia_centavos' | 'abatimento_compartilhado'>): {
  sentLabel: string;
  sentNote: string | null;
  offsetLabel: string;
  sharedLabel: string | null;
  netLabel: string | null;
};

export declare function buildStreamerPdfTables(input: {
  balanceSummary: StreamerSummary | null | undefined;
  periodSummary?: StreamerSummary | null | undefined;
  salesItems: StreamerSaleItem[];
  salesTotal?: number;
  payoutItems: StreamerPayoutItem[];
  payoutsTotal?: number;
  formatDateTime: (iso?: string | null) => string;
}): PdfTable[];
