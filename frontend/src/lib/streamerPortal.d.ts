import type { PdfTable } from './reportPdf';

export type OriginKey = 'real' | 'teste' | 'indefinida';
export type PortalProfile = 'staff' | 'owner' | 'streamer' | 'dual' | 'none';
export type PortalTabId = 'dashboard' | 'cadastro' | 'recebimento' | 'suporte' | 'ajuda';
export type PeriodPreset = '30d' | 'this_month' | 'last_month' | 'all' | 'custom';
export type SaleSituation = 'enviada' | 'liberada' | 'retida' | 'cancelada';

export type OriginTotals = {
  disponivel_centavos: number;
  aguardando_7_dias_centavos: number;
  aguardando_24_horas_centavos: number;
  retido_centavos: number;
  enviado_centavos: number;
};

export type StreamerSummary = {
  totais: Record<OriginKey, OriginTotals>;
  cupom: { code: string | null; commission_bps: number; usos: Record<OriginKey, number> } | null;
  por_dia: { origem: OriginKey; dia: string; quantidade: number; centavos: number }[];
  por_mes: { origem: OriginKey; mes: string; quantidade: number; centavos: number }[];
  por_jogo: { origem: OriginKey; jogo: string; quantidade: number; centavos: number }[];
  por_situacao: { origem: OriginKey; situacao: SaleSituation; quantidade: number; centavos: number }[];
};

export type StreamerSaleItem = {
  data: string;
  jogo: string;
  cupom: string;
  comissao_centavos: number;
  origem: OriginKey;
  situacao: SaleSituation;
  motivo: string | null;
};

export type StreamerSalesPage = {
  itens: StreamerSaleItem[];
  pagina: number;
  limite: number;
  total: number;
};

export type StreamerPayoutItem = {
  data: string;
  tipo: 'pix' | 'stripe';
  lote: string | null;
  enviado_centavos: number;
  abatido_centavos: number;
  retido_centavos: number;
  liquido_transferencia_centavos: number | null;
  abatimento_compartilhado: boolean;
  situacao: 'enviado' | 'retido';
  origem: OriginKey;
};

export type StreamerPayoutsPage = {
  itens: StreamerPayoutItem[];
  pagina: number;
  limite: number;
  total: number;
};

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

export declare function sidebarPortalEntry(input: {
  roles?: string[];
  isStreamer?: boolean;
  staff?: boolean;
  superadmin?: boolean;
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
export declare function availableOrigins(summary: StreamerSummary | null | undefined): OriginKey[];
export declare function pickDefaultOrigin(summary: StreamerSummary | null | undefined, current?: OriginKey | null): OriginKey;

export declare function buildDailySeries(
  porDia: StreamerSummary['por_dia'] | undefined,
  origin: OriginKey,
  de?: string,
  ate?: string,
): { day: string; quantidade: number; centavos: number }[];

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

export declare function payoutOffsetDisplay(row: Pick<StreamerPayoutItem, 'enviado_centavos' | 'abatido_centavos' | 'liquido_transferencia_centavos' | 'abatimento_compartilhado'>): {
  sentLabel: string;
  sentNote: string | null;
  offsetLabel: string;
  sharedLabel: string | null;
  netLabel: string | null;
};

export declare function buildStreamerPdfTables(
  summary: StreamerSummary | null | undefined,
  salesItems: StreamerSaleItem[],
  payoutItems: StreamerPayoutItem[],
  formatDateTime: (iso?: string | null) => string,
): PdfTable[];
