"""Card 597 (pacote 4): repasse semanal automático no Stripe de teste."""
from datetime import datetime, timedelta

import pytest
from psycopg.types.json import Jsonb

from app.core.db import all_, one, tx
from app.services import stripe_payouts, stripe_splits
from conftest import admin_api
from test_card597_split import LATER, _account, _audit, _sale, _sql, connect  # noqa: F401 (fixture)

TZ = stripe_payouts.TZ


@pytest.fixture(autouse=True)
def sem_lotes_antigos(world):
    _sql('delete from stripe_batches')   # a limpeza entre testes não alcança os lotes (nada aponta para pagamentos)


def _set(key, value):
    _sql('''insert into global_settings(key,value) values (%s,%s)
            on conflict (key) do update set value=excluded.value''', key, Jsonb(value))


def _schedule(moment):
    local = moment.astimezone(TZ)
    _set('stripe_payout_weekday', local.weekday())
    _set('stripe_payout_hour', local.hour)


def _items():
    with tx() as conn:
        return all_(conn, 'select * from stripe_batch_items order by updated_at')


def _summaries():
    with tx() as conn:
        return all_(conn, "select user_id from notification_deliveries where event_code='stripe_payout_summary'")


@pytest.mark.parametrize('now, expected', [
    (datetime(2026, 12, 28, 10, 0, tzinfo=TZ), datetime(2026, 12, 28, 10, tzinfo=TZ)),    # segunda, na hora
    (datetime(2026, 12, 28, 9, 59, tzinfo=TZ), datetime(2026, 12, 21, 10, tzinfo=TZ)),    # ainda não chegou
    (datetime(2026, 12, 31, 8, 0, tzinfo=TZ), datetime(2026, 12, 28, 10, tzinfo=TZ)),
])
def test_horario_agendado(now, expected):
    assert stripe_payouts.slot(now, 0, 10) == expected


def test_lote_envia_uma_vez_e_resume_por_pessoa(world, freeze, connect, monkeypatch):
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    _account(sale.person, connect)
    _schedule(LATER)
    assert stripe_payouts.run_due() == 1 and stripe_payouts.run_due() == 0
    assert sorted(c.data['amount'] for c in connect.posts()) == [100, 300]
    assert [i['status'] for i in _items()] == ['sent'] and len(_summaries()) == 2
    assert [a['details'] for a in _audit('payment.stripe_batch_finished')] == [{'sent': 1}]
    with tx() as conn:
        assert all(r['batch_id'] for r in all_(conn, 'select batch_id from stripe_transfers'))


@pytest.mark.parametrize('caso', ['mercado_pago', 'pagamento_real', 'sem_chave', 'fora_do_prazo'])
def test_lote_nao_roda(world, freeze, connect, monkeypatch, caso):
    from app.config import settings
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    _schedule(LATER - timedelta(hours=25) if caso == 'fora_do_prazo' else LATER)
    if caso == 'mercado_pago':
        _set('payment_gateway', 'mercadopago')
    if caso == 'pagamento_real':
        _set('payments_live', True)
    if caso == 'sem_chave':
        monkeypatch.setattr(settings, 'stripe_secret_key', '')
    assert stripe_payouts.run_due() == 0 and connect.posts() == []


def test_retido_entra_no_lote_seguinte(world, freeze, connect, monkeypatch):
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    streamer = _account(sale.person, connect, 'restricted')
    _schedule(LATER)
    stripe_payouts.run_due()
    assert [i['status'] for i in _items()] == ['held'] and len(connect.posts()) == 1
    connect.capability[streamer] = 'active'
    freeze(LATER + timedelta(days=7))
    assert stripe_payouts.run_due() == 1
    assert [c.data['amount'] for c in connect.posts()] == [300, 100]


def test_falha_repete_e_depois_avisa(world, freeze, connect, monkeypatch):
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    _account(sale.person, connect)
    admin_api('chefe_lote')
    _schedule(LATER)
    connect.fail = 'refused'
    stripe_payouts.run_due()
    assert [i['status'] for i in _items()] == ['retry'] and _audit('payment.stripe_batch_finished') == []
    assert stripe_payouts.run_due() == 0                       # espera antes de repetir
    for minutes in (11, 22):
        freeze(LATER + timedelta(minutes=minutes))
        assert stripe_payouts.run_due() == 1
    assert [(i['status'], i['attempts']) for i in _items()] == [('failed', 3)]
    with tx() as conn:
        assert one(conn, "select 1 from notification_deliveries where event_code='stripe_money_alert'")


def test_divergente_ou_repetida_avisa_sem_derrubar(world, freeze, connect, monkeypatch):
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    _account(sale.person, connect)
    admin_api('chefe_lote2')
    _schedule(LATER)
    stripe_payouts.run_due()
    twin = dict(connect.transfers[0], id='tr_dobro')          # alguém criou de novo por fora
    connect.transfers.append(twin)
    r = sale.boss.post(f'/admin/stripe-splits/{sale.pid}/transfer', json={'reason': 'Conferir'})
    assert r.status_code == 200, r.text
    assert len(_audit('payment.stripe_transfer_mismatch')) == 1
    stripe_splits.record_due()
    with tx() as conn:
        split = one(conn, 'select excess_cents from stripe_splits where payment_id=%s', (sale.pid,))
    assert split['excess_cents'] >= 0 and len(connect.posts()) == 2


def test_so_superadmin_muda_dia_e_hora(world):
    boss, _ = admin_api('chefe_hora')
    assert boss.put('/admin/settings/stripe_payout_hour', json={'value': 9, 'reason': 'Teste do dono'}).status_code == 200
    assert boss.put('/admin/settings/stripe_payout_hour', json={'value': 24, 'reason': 'Teste do dono'}).status_code == 422
    ordinary, _ = admin_api('admin_hora', role='admin')
    assert ordinary.put('/admin/settings/stripe_payout_weekday', json={'value': 1}).status_code == 403
