export type OriginKey = 'real' | 'teste' | 'indefinida';
export type PortalProfile = 'staff' | 'owner' | 'streamer' | 'dual' | 'none';
export type PortalTabId = 'dashboard' | 'cadastro' | 'retido' | 'recebimento' | 'suporte' | 'ajuda';
export type PeriodPreset = '30d' | 'this_month' | 'last_month' | 'all' | 'custom';
export type SaleSituation = 'enviada' | 'liberada' | 'retida' | 'cancelada';

export type OriginTotals = {
  disponivel_centavos: number;
  disponivel_bruto?: number;
  aguardando_7_dias_centavos: number;
  aguardando_24_horas_centavos: number;
  retido_centavos: number;
  enviado_centavos: number;
  divida_centavos?: number;
  divida_em_aberto?: number;
};

export type StreamerSummary = {
  totais: Record<OriginKey, OriginTotals>;
  divida_compartilhada?: boolean;
  abatimento_proximo_lote?: boolean;
  aviso_abatimento?: string | null;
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
  data_pix?: string | null;
  tipo: 'pix' | 'stripe';
  lote: string | null;
  enviado_centavos: number;
  abatido_centavos: number;
  retido_centavos: number;
  revertido_centavos?: number;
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
