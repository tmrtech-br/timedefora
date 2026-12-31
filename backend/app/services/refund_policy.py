"""Card 657: regra única de reembolso do cancelamento pelo jogador.

`evaluate` decide a faixa, o valor e o texto; `load` busca os fatos da reserva. O cancelamento
executa o resultado, a consulta da reserva o mostra antes de confirmar e a tela da equipe o usa
como sugestão. Nenhuma tela calcula valor.

Faixas, nesta ordem, sempre sobre o que foi efetivamente pago e ainda não devolvido:
reposição por falha nossa (100%); até 7 dias da compra e antes do início (100%); mais de 7 dias
com a antecedência mínima (100%); mais de 7 dias sem ela (parte retida em definitivo); depois do
início, sessão usada ou ausência (nada automático, análise da equipe).
"""
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from ..core import timeutil
from . import recovery

WITHDRAWAL_WINDOW = timedelta(days=7)
AUTOMATIC_BANDS = ('platform', 'withdrawal', 'early', 'late')


@dataclass(frozen=True)
class Facts:
    payment: dict | None          # venda original (a reposição não tem pagamento próprio)
    refundable_cents: int         # pago e ainda não comprometido com estorno
    purchased_at: datetime | None
    reference_starts_at: datetime  # horário usado para contar a antecedência
    used: bool                     # o jogador já se conectou


@dataclass(frozen=True)
class Quote:
    band: str
    refund_cents: int
    retained_cents: int
    message: str

    @property
    def automatic(self) -> bool:
        return self.band in AUTOMATIC_BANDS

    def as_dict(self) -> dict:
        return {**asdict(self), 'automatic': self.automatic}


def balance(conn, r: dict) -> tuple[dict | None, int]:
    """Pagamento da venda original e quanto dele ainda pode ser devolvido por esta reserva.

    Chamar com a reserva (e a de origem, se for reposição) já travada antes de gastar o saldo.
    """
    pay = recovery._paid(conn, r)
    if not pay:
        return None, 0
    committed = conn.execute("""select coalesce(sum(amount_cents),0) s from refunds where payment_id=%s
        and status in ('requested','processing','completed')""", (pay['id'],)).fetchone()['s']
    refundable = max(0, pay['amount_cents'] - int(committed))
    if r.get('rescheduled_from'):
        # Só o crédito levado para a reposição, menos o que já saiu dele. O estornado antes de a
        # reposição existir já ficou fora do crédito.
        spent = conn.execute("""select coalesce(sum(amount_cents),0) s from refunds where payment_id=%s
            and status in ('requested','processing','completed') and created_at>=%s""",
                             (pay['id'], r['created_at'])).fetchone()['s']
        refundable = min(refundable, max(0, r['price_cents'] - int(spent)))
    return pay, refundable


def load(conn, r: dict) -> Facts:
    """Fatos da reserva para a regra. Poucas consultas: a sala de espera pergunta a cada poucos segundos."""
    pay, refundable = balance(conn, r)
    used = bool(conn.execute('select 1 from game_sessions where reservation_id=%s and first_connected_at is not null limit 1',
                             (r['id'],)).fetchone())
    reference = r['starts_at']
    if r.get('mode') == 'queue':
        # O sistema pode antecipar a vez na fila: conta o horário informado na confirmação da compra.
        bought = conn.execute("""select (new_data->>'starts_at')::timestamptz starts_at from audit_logs
            where table_name='reservations' and record_id=%s and new_data->>'status'='confirmed'
            order by id limit 1""", (str(r['id']),)).fetchone()
        if bought and bought['starts_at']:
            reference = max(reference, bought['starts_at'])
    purchased_at = (pay or {}).get('approved_at') or r.get('confirmed_at') or r.get('created_at')
    return Facts(pay, refundable, purchased_at, reference, used)


def evaluate(r: dict, facts: Facts, now: datetime, settings: dict) -> Quote:
    paid = facts.refundable_cents
    if r['status'] == 'needs_resolution':
        return Quote('review', 0, 0, 'Esta reserva está em análise por um problema na entrega. '
                                     'A equipe avalia a devolução.')
    minimum = int(settings['cancel_full_refund_min_minutes_before'])
    short_notice = (facts.reference_starts_at - now) < timedelta(minutes=minimum)
    # Início já passado nunca cai na faixa com retenção: vai para a análise da equipe.
    # 'active' sem conexão é só o console já preparado: antes do início, ainda dá para cancelar.
    if (r['status'] not in ('confirmed', 'active') or facts.used or facts.reference_starts_at <= now
            or (short_notice and r['starts_at'] <= now)):
        return Quote('manual', 0, 0, 'O horário já começou ou a sessão já foi usada: não há devolução automática. '
                                     'Esquecer o horário ou não comparecer não dá direito a devolução. '
                                     'Seu pedido vai para análise da equipe.')
    full = timeutil.money(paid)
    if r.get('rescheduled_from') or r.get('multiplayer_resolution_required'):
        return Quote('platform', paid, 0, _full_text('Reserva ligada a uma falha da plataforma', full, paid))
    if facts.purchased_at and now - facts.purchased_at <= WITHDRAWAL_WINDOW:
        return Quote('withdrawal', paid, 0, _full_text('Cancelamento em até 7 dias da compra e antes do início', full, paid))
    if not short_notice:
        return Quote('early', paid, 0, _full_text(f'Cancelamento com pelo menos {minimum} minutos de antecedência', full, paid))
    pct = min(100, max(0, int(settings['cancel_late_retention_pct'])))
    retained = paid * pct // 100
    if not retained:
        return Quote('late', paid, 0, _full_text(f'Cancelamento com menos de {minimum} minutos para o início', full, paid))
    return Quote('late', paid - retained, retained,
                 f'Faltam menos de {minimum} minutos para o início e a compra tem mais de 7 dias: '
                 f'devolução de {timeutil.money(paid - retained)}. Os outros {timeutil.money(retained)} ({pct}%) '
                 'ficam retidos de forma definitiva.')


def _full_text(situation: str, amount: str, cents: int) -> str:
    return f'{situation}: devolução integral de {amount}.' if cents else f'{situation}: não há valor pago a devolver.'


def quote(conn, r: dict, settings: dict, now: datetime | None = None) -> Quote:
    return evaluate(r, load(conn, r), now or timeutil.now(), settings)
