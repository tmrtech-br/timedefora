export const TZ = 'America/Fortaleza';

const shortPartsFormatter = new Intl.DateTimeFormat('pt-BR', {
  timeZone: TZ,
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  weekday: 'short',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
});

function dateParts(value: string | number | Date) {
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  const parts = Object.fromEntries(shortPartsFormatter.formatToParts(date).map((part) => [part.type, part.value]));
  return {
    year: parts.year,
    month: parts.month,
    day: parts.day,
    weekday: (parts.weekday ?? '').replace(/\.$/, ''),
    hour: parts.hour,
    minute: parts.minute,
  };
}

export function dateKey(value?: string | number | Date | null) {
  if (value == null || value === '') return '';
  const parts = dateParts(value);
  return parts ? `${parts.year}-${parts.month}-${parts.day}` : '';
}

export function shortDay(value?: string | number | Date | null, includeYear = false) {
  if (value == null || value === '') return '—';
  const parts = dateParts(value);
  if (!parts) return '—';
  const currentYear = dateParts(Date.now())?.year;
  const showYear = includeYear || (currentYear !== undefined && parts.year !== currentYear);
  return `${parts.weekday}, ${parts.day}/${parts.month}${showYear ? `/${parts.year}` : ''}`;
}

export function shortTime(value?: string | number | Date | null) {
  if (value == null || value === '') return '—';
  const parts = dateParts(value);
  if (!parts) return '—';
  return `${parts.hour}:${parts.minute}`;
}

export function shortDateTime(value?: string | number | Date | null) {
  if (value == null || value === '') return '—';
  const parts = dateParts(value);
  if (!parts) return '—';
  return `${shortDay(value)} · ${shortTime(value)}`;
}

export function shortRange(
  start?: string | number | Date | null,
  end?: string | number | Date | null,
  { omitSameDayDate = false } = {},
) {
  if (start == null || start === '' || end == null || end === '') return '—';
  const s = dateParts(start);
  const e = dateParts(end);
  if (!s || !e) return '—';
  const startMs = new Date(start).getTime();
  const endMs = new Date(end).getTime();
  const sameDay = s.year === e.year && s.month === e.month && s.day === e.day;
  if (sameDay) {
    const times = `${shortTime(start)} – ${shortTime(end)}`;
    return omitSameDayDate ? times : `${shortDay(start)} · ${times}`;
  }
  const endsAtMidnight = e.hour === '00' && e.minute === '00' && endMs > startMs;
  if (endsAtMidnight && dateKey(endMs - 1) === `${s.year}-${s.month}-${s.day}`) {
    const times = s.hour === '00' && s.minute === '00' ? 'Dia inteiro' : `${shortTime(start)} – 24:00`;
    return omitSameDayDate ? times : `${shortDay(start)} · ${times}`;
  }
  const sameYear = s.year === e.year;
  return `${shortDay(start, !sameYear)} · ${shortTime(start)} – ${shortDay(end, !sameYear)} · ${shortTime(end)}`;
}

export const money = (cents?: number | null) =>
  cents == null ? '—' : (cents / 100).toLocaleString('pt-BR', { style: 'currency', currency: 'BRL', minimumFractionDigits: cents % 100 ? 2 : 0 });

const real = new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'BRL' });
export const moneyWithCents = (cents?: number | null) => cents == null ? '—' : real.format(cents / 100);

export const moneyShort = (cents?: number | null) => (cents == null ? '—' : `R$ ${(cents / 100).toLocaleString('pt-BR', { maximumFractionDigits: 2 })}`);

export const dateTime = (iso?: string | null) =>
  iso ? new Date(iso).toLocaleString('pt-BR', { timeZone: TZ, day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit' }) : '—';

export const time = (iso?: string | null) =>
  iso ? new Date(iso).toLocaleTimeString('pt-BR', { timeZone: TZ, hour: '2-digit', minute: '2-digit' }) : '—';

export const duration = (seconds: number) => {
  const s = Math.max(0, Math.floor(seconds));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
  return h ? `${h}:${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}` : `${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}`;
};

export const minutesLabel = (m?: number | null) => (m == null ? '—' : m < 60 ? `${m} min` : `${Math.floor(m / 60)}h${String(m % 60).padStart(2, '0')}`);

export const RESERVATION_STATUS: Record<string, string> = {
  pending_payment: 'Aguardando pagamento', confirmed: 'Confirmada', active: 'Em andamento', completed: 'Concluída',
  no_show: 'Ausência', cancelled: 'Cancelada', expired: 'Expirada', needs_resolution: 'Em resolução', refunded: 'Reembolsada',
};
export const PAYMENT_STATUS: Record<string, string> = {
  created: 'Criado', pending: 'Pendente', approved: 'Aprovado', rejected: 'Recusado', cancelled: 'Cancelado',
  expired: 'Expirado', refunded: 'Reembolsado', charged_back: 'Contestado',
};
export const QUEUE_STATUS: Record<string, string> = { playing: 'jogando', next: 'próximo', waiting: 'aguardando' };
export const PLATFORM_SHORT: Record<string, string> = { PS5: 'PS5', PS4: 'PS4', XBOX_SERIES: 'Xbox Series', XBOX_ONE: 'Xbox One', SWITCH: 'Nintendo Switch' };
export const CANCEL_REQUEST_STATUS: Record<string, string> = { requested: 'Em análise', approved: 'Aprovada', denied: 'Recusada' };
export const DATA_REQUEST_STATUS: Record<string, string> = { open: 'Aberta', in_progress: 'Em andamento', completed: 'Concluída', rejected: 'Recusada', excluido: 'Excluído' };
export const SESSION_STATUS: Record<string, string> = { ready: 'Pronta', active: 'Em andamento', ended: 'Encerrada', expired: 'Expirada', failed: 'Falhou' };
export const TICKET_STATUS: Record<string, string> = { open: 'Aberto', in_progress: 'Em andamento', resolved: 'Resolvido', closed: 'Fechado' };
export const TICKET_CATEGORY: Record<string, string> = { geral: 'Geral', pagamento: 'Pagamento', sessao: 'Sessão', conta: 'Conta', reembolso: 'Reembolso', tecnico: 'Técnico', aluguel: 'Aluguel de console' };

/** Só a hora quando é hoje; com dia e mês quando não é. */
export const timeWithDay = (iso?: string | null) =>
  !iso ? '—' : dateKey(iso) === dateKey(Date.now()) ? time(iso) : `${new Date(iso).toLocaleDateString('pt-BR', { timeZone: TZ, day: '2-digit', month: '2-digit' })} ${time(iso)}`;
