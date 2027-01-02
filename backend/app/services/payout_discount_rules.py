"""Card 661: regras puras dos descontos no repasse (prazos, retenção e compensação), sem acesso a banco.

Situações: pending_notice (falta o aviso no portal ou o e-mail) -> open (prazo para contestar) ->
confirmed (prazo vencido sem contestação) ou contested -> decided (suporte) ou released (sem decisão no prazo).
"""
from __future__ import annotations

from datetime import date, datetime

from .streamer_review_deadline import BRASILIA, checked_deadline

CONTEST_BUSINESS_DAYS = 5
DECISION_BUSINESS_DAYS = 10


def contest_due(portal_at: datetime | None, email_at: datetime | None, holidays: set[date]) -> date | None:
    """Conta do aviso que ocorrer por último. Sem um deles, ou sem calendário do período, não há prazo."""
    if portal_at is None or email_at is None:
        return None
    return checked_deadline(max(portal_at, email_at), CONTEST_BUSINESS_DAYS, 'business', holidays)


def decision_due(contested_at: datetime, holidays: set[date]) -> date | None:
    return checked_deadline(contested_at, DECISION_BUSINESS_DAYS, 'business', holidays)


def _past(due: date | None, now: datetime) -> bool:
    """O prazo vale até as 23:59 de Brasília do último dia."""
    return due is not None and now.astimezone(BRASILIA).date() > due


def can_contest(item: dict, now: datetime) -> bool:
    return item['status'] in ('pending_notice', 'open') and not _past(item['contest_due'], now)


def next_status(item: dict, now: datetime, *, blocked: bool) -> str:
    """`blocked`: incidente, cancelamento ou remarcação em aberto na venda."""
    if item['status'] == 'open' and _past(item['contest_due'], now):
        return 'confirmed'
    if item['status'] == 'contested' and not blocked and _past(item['decision_due'], now):
        return 'released'
    return item['status']


def target_cents(item: dict) -> int:
    """Quanto deve estar fora dos repasses da pessoa nesta situação."""
    if item['status'] in ('contested', 'confirmed'):
        return item['amount_cents']
    if item['status'] == 'decided':
        return item['approved_cents']
    return 0


def plan(items: list[dict], gross_cents: int) -> list[tuple]:
    """Movimentos deste repasse: positivo retém, negativo devolve. Líquido = bruto - soma dos movimentos.

    As devoluções entram primeiro; o que não couber no repasse fica como saldo para os seguintes.
    """
    moves = [(i['id'], target_cents(i) - i['applied_cents']) for i in items]
    returns = [m for m in moves if m[1] < 0]
    available = gross_cents - sum(cents for _, cents in returns)
    deductions = []
    for item_id, cents in moves:
        cents = min(cents, available)
        if cents > 0:
            deductions.append((item_id, cents))
            available -= cents
    return returns + deductions
