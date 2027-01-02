// Card 666: qual quadro da parceria o portal mostra, a partir da resposta de /streamer/partnership.

const DAY_MS = 86400000;
const PAUSE_DAYS = 30;
const RECENT_DAYS = 7;
export const PAUSE_WARNING_DAYS = 5;

const saoPaulo = new Intl.DateTimeFormat('pt-BR', {
  timeZone: 'America/Sao_Paulo', day: '2-digit', month: '2-digit', year: 'numeric',
});

/** Data sem hora (`AAAA-MM-DD`) fica como veio; instante vira a data de Brasília. */
export function partnershipDay(value) {
  if (!value) return '';
  if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return value.split('-').reverse().join('/');
  return saoPaulo.format(new Date(value));
}

function latest(history, ...events) {
  return history.find((item) => events.includes(item.event)) ?? null;
}

/** `null` com os avisos desligados: o portal fica como antes. */
export function partnershipView(data, now = new Date()) {
  if (!data?.notices_enabled) return null;
  const history = data.history ?? [];
  const pauseEvent = latest(history, 'paused');
  const pause = data.paused_at && data.pause_until ? {
    since: data.paused_at,
    until: data.pause_until,
    day: Math.min(PAUSE_DAYS, Math.max(1, Math.floor((now - new Date(data.paused_at)) / DAY_MS) + 1)),
    daysLeft: Math.max(0, Math.ceil((new Date(data.pause_until) - now) / DAY_MS)),
    reason: pauseEvent?.reason ?? '',
  } : null;

  let banner = null;
  if (data.state === 'ended') {
    const ended = latest(history, 'ended');
    // Só o job encerra no fim do prazo; a equipe encerrando é na hora, mesmo com data já marcada.
    banner = ended?.actor_role === 'superadmin' ? 'ended_now' : 'ended';
  } else if (data.exit_origin === 'platform') {
    banner = data.effective_date ? 'termination' : 'termination_pending';
  } else if (data.exit_origin === 'streamer') {
    banner = 'exit';
  } else if (data.state === 'paused') {
    banner = 'paused';
  }

  const last = history[0];
  let recent = null;
  if (last && now - new Date(last.occurred_at) <= RECENT_DAYS * DAY_MS) {
    if (last.event === 'resumed' || last.event === 'pause_expired') recent = 'resumed';
    else if (last.event === 'exit_cancelled' || last.event === 'termination_cancelled') recent = 'cancelled';
  }

  return {
    banner,
    recent,
    recentAt: last?.occurred_at ?? null,
    pause,
    reason: latest(history, 'ended', 'termination_requested')?.reason ?? '',
    // A data só mudou em relação ao aviso do portal quando o e-mail saiu em outro dia.
    redated: Boolean(data.email_sent_at && data.portal_notice_at
      && partnershipDay(data.email_sent_at) !== partnershipDay(data.portal_notice_at)),
    showCard: data.state === 'active' && !data.exit_origin,
  };
}
