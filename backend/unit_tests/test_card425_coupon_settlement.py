"""Card 425: com cupom, o repasse é calculado sobre o preço cheio; o desconto sai da plataforma."""
from types import SimpleNamespace

import pytest

from app.services import owner_payouts, owner_settlements


def _refresh(monkeypatch, *, price=2000, total=1500, coupon='c', refunded=0, payment=True, approved=None):
    writes = []
    reservation = dict(id='r', owner_user_id='o', owner_share_bps=3000, price_cents=price,
                       total_cents=total, coupon_id=coupon)

    def one(conn, query, args):
        if query.lstrip().startswith('insert'):
            writes.append(args)
            return dict(id='st')
        if 'sum(' in query:
            return dict(refunded_cents=refunded)
        if 'from reservations' in query:
            return reservation
        if 'from game_sessions' in query:
            return dict(id='s', ended_at=True, end_reason='completed')
        if 'from owner_settlements' in query:
            return None
        return {'?column?': 1} if payment else None

    monkeypatch.setattr(owner_settlements, 'one', one)
    monkeypatch.setattr(owner_settlements, 'all_', lambda *a: [] if approved is None else [
        dict(resolved_at=True, owner_fault='console', owner_approved_cents=approved)])
    monkeypatch.setattr(owner_settlements, 'audit_event', lambda *a, **kw: None)
    monkeypatch.setattr(owner_payouts, 'cancel_stale', lambda *a, **kw: 0)
    owner_settlements.refresh(SimpleNamespace(execute=lambda *a: SimpleNamespace(fetchall=lambda: [])), 'r')
    base, share, amount, status, hold_reason = writes[-1][-5:]
    assert share == 3000
    if total == 0 and coupon and base:
        assert hold_reason == 'Cupom integral, sem pagamento no provedor; revisão humana necessária.'
    return base, amount, status


@pytest.mark.parametrize('kwargs,expected', [
    ({}, (2000, 600, 'eligible')),
    # Estorno parcial: metade do valor pago devolvida, metade da parte.
    ({'refunded': 750}, (2000, 300, 'eligible')),
    ({'refunded': 1500}, (2000, 0, 'cancelled')),
    ({'refunded': 1600}, (2000, 0, 'cancelled')),
    ({'approved': 500}, (2000, 500, 'eligible')),
    # Sem cupom nada muda, inclusive a reposição gratuita (total zero, sem cupom).
    ({'coupon': None, 'total': 2000, 'refunded': 1000}, (2000, 300, 'eligible')),
    ({'coupon': None, 'total': 0, 'payment': False}, (0, 0, 'cancelled')),
    # Cupom integral anterior à trava mantém valor cheio e fica em revisão.
    ({'total': 0, 'payment': False}, (2000, 600, 'held')),
])
def test_base_do_repasse(monkeypatch, kwargs, expected):
    assert _refresh(monkeypatch, **kwargs) == expected
