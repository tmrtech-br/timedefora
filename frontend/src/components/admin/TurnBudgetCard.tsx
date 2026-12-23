'use client';
import { Radio } from 'lucide-react';
import { Gauge, STATUS_TONE, VizCard } from '@/components/admin/charts';
import { useAuth } from '@/lib/auth';
import { dateTime } from '@/lib/format';
import { useApi } from '@/lib/hooks';

type Budget = {
  enabled: boolean; limit_bytes: number; used_bytes: number; reserved_bytes: number; reported_bytes: number;
  measurement: 'off' | 'ok' | 'unavailable'; measured_bytes: number | null; measured_at: string | null;
  hours_left: number; resets_at: string;
};

const gb = (bytes: number) => `${new Intl.NumberFormat('pt-BR', { maximumFractionDigits: 1 }).format(bytes / 1e9)} GB`;

export function TurnBudgetCard() {
  const { me } = useAuth();
  const allowed = !!me?.roles.some((role) => role === 'admin' || role === 'superadmin');
  const { data } = useApi<Budget>(allowed ? '/admin/turn-budget' : null, 60000);
  if (!data) return null;
  const percent = data.limit_bytes ? (data.used_bytes / data.limit_bytes) * 100 : 100;
  const tone = percent >= 100 ? STATUS_TONE.critical : percent >= 70 ? STATUS_TONE.warning : STATUS_TONE.good;
  const measured = data.measurement === 'ok' && data.measured_bytes !== null
    ? `${gb(data.measured_bytes)}${data.measured_at ? ` (${dateTime(data.measured_at)})` : ''}`
    : data.measurement === 'off' ? 'chave não configurada' : 'indisponível';
  return <VizCard index={7} className="viz-span-6 viz-turn" title="Vídeo pelo servidor de apoio neste mês" icon={Radio}
    subtitle={data.enabled ? `Zera em ${dateTime(data.resets_at)}` : 'Servidor de apoio desligado'}>
    <div className="viz-gauges">
      <Gauge value={percent} label={`${gb(data.used_bytes)} de ${gb(data.limit_bytes)}`} color={tone} />
    </div>
    <div className="viz-status-row">
      <span className="viz-chip">Reservado <b>{gb(data.reserved_bytes)}</b></span>
      <span className="viz-chip">Informado pelos navegadores <b>{gb(data.reported_bytes)}</b></span>
      <span className="viz-chip">Medido pela Cloudflare <b>{measured}</b></span>
      <span className="viz-chip">Restam, no pior caso <b>{Math.floor(data.hours_left)} h</b></span>
    </div>
  </VizCard>;
}
