"""Card 597 (pacote 4): repasse semanal automático no Stripe de teste."""
from datetime import datetime, timedelta

import pytest
from psycopg.types.json import Jsonb

from app.core.db import all_, one, tx
from app.services import stripe_payouts, stripe_splits
from conftest import admin_api
from test_card597_split import LATER, _account, _audit, _refund, _sale, _sql, connect  # noqa: F401 (fixture)
from test_card597_stripe import booking, checkout, pay_row, use_stripe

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


@pytest.mark.parametrize('caso', ['mercado_pago', 'pagamento_real', 'sem_chave'])
def test_lote_nao_roda(world, freeze, connect, monkeypatch, caso):
    from app.config import settings
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    _schedule(LATER)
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
    assert split['excess_cents'] == 300 and len(connect.posts()) == 2


def test_so_superadmin_muda_dia_e_hora(world):
    boss, _ = admin_api('chefe_hora')
    assert boss.put('/admin/settings/stripe_payout_hour', json={'value': 9, 'reason': 'Teste do dono'}).status_code == 200
    assert boss.put('/admin/settings/stripe_payout_hour', json={'value': 24, 'reason': 'Teste do dono'}).status_code == 422
    ordinary, _ = admin_api('admin_hora', role='admin')
    assert ordinary.put('/admin/settings/stripe_payout_weekday', json={'value': 1}).status_code == 403


def test_resposta_perdida_no_lote_nao_vira_falha(world, freeze, connect, monkeypatch):
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    _account(sale.person, connect)
    admin_api('chefe_lote3')
    _schedule(LATER)
    connect.fail = 'lost'
    stripe_payouts.run_due()
    connect.fail = None
    freeze(LATER + timedelta(minutes=6))
    stripe_splits.reconcile_sending()                     # adota antes da repetição
    stripe_payouts.run_due()
    assert [i['status'] for i in _items()] == ['sent'] and len(connect.posts()) == 2
    assert [a['details'] for a in _audit('payment.stripe_batch_finished')] == [{'sent': 1}]
    with tx() as conn:
        assert not one(conn, "select 1 from notification_deliveries where event_code='stripe_money_alert'")


def test_conferencia_durante_o_envio_nao_cria_divergencia(world, freeze, connect, monkeypatch):
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    _account(sale.person, connect)
    connect.fail = 'lost'
    stripe_splits.transfer(sale.pid, None, 'envio em curso')
    connect.fail = None
    real = stripe_splits.all_

    def racing(conn, query, *args):
        if "status<>'created'" in query and 'for update' in query:   # o envio grava bem agora
            for t in connect.transfers:
                _sql("""update stripe_transfers set status='created', stripe_transfer_id=%s
                         where payment_id=%s and status='sending' and owner_cents + streamer_cents=%s""",
                     t['id'], sale.pid, t['amount'])
        return real(conn, query, *args)

    monkeypatch.setattr(stripe_splits, 'all_', racing)
    stripe_splits._reconcile(sale.pid, None, 'botão ao mesmo tempo')
    with tx() as conn:
        assert not all_(conn, 'select 1 from stripe_divergences')
    assert _audit('payment.stripe_transfer_mismatch') == []


def test_horario_perdido_roda_uma_vez_com_aviso(world, freeze, connect, monkeypatch):
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    _account(sale.person, connect)
    admin_api('chefe_lote4')
    _schedule(LATER)
    freeze(LATER + timedelta(days=2))                     # API fora na hora marcada
    assert stripe_payouts.run_due() == 1 and stripe_payouts.run_due() == 0
    assert [i['status'] for i in _items()] == ['sent']
    with tx() as conn:
        assert one(conn, "select 1 from notification_deliveries where event_code='stripe_money_alert'")
    _schedule(LATER - timedelta(days=1))                  # horário anterior ao já cumprido: não roda de novo
    assert stripe_payouts.run_due() == 0 and len(connect.posts()) == 2


def test_chave_nova_apos_uma_hora_sem_resposta(world, freeze, connect, monkeypatch):
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    _account(sale.person, connect)
    connect.fail = 'down'
    for minutes in (0, 20, 40, 61):                       # tentar de novo não reinicia a contagem
        freeze(LATER + timedelta(minutes=minutes))
        stripe_splits.transfer(sale.pid, None, 'tentativa')
    keys = [c.headers['Idempotency-Key'] for c in connect.posts()]
    assert len(keys) == 8 and len(set(keys[:6])) == 2 and not set(keys[6:]) & set(keys[:6])


def test_conferencia_faz_rodizio(world, freeze, connect, monkeypatch):
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    _account(sale.person, connect)
    connect.fail = 'down'
    stripe_splits.transfer(sale.pid, None, 'sem resposta')
    other, api, rid = booking(world, freeze, 'cliente_rodizio')
    use_stripe(other, sale.owner, sale.person, monkeypatch=monkeypatch)
    assert checkout(api, rid).status_code == 200
    second = pay_row(rid)['id']
    _sql("""insert into stripe_transfers(payment_id, owner_cents, streamer_cents, status, claimed_at)
            values (%s,100,0,'sending',%s)""", second, LATER)
    freeze(LATER + timedelta(minutes=30))
    for _ in range(2):                                    # uma por vez: cada chamada pega a outra venda
        assert stripe_splits.reconcile_sending(limit=1) == 1
        freeze(LATER + timedelta(minutes=31))
    with tx() as conn:
        assert not all_(conn, 'select 1 from stripe_transfers where checked_at is null')


def test_venda_antiga_ja_transferida_continua_no_excesso(world, freeze, connect, monkeypatch):
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    _account(sale.person, connect)
    stripe_splits.transfer(sale.pid, None, 'repasse')
    _sql('update payments set created_at=%s where id=%s', LATER - timedelta(days=100), sale.pid)
    _refund(sale, connect, 900)
    stripe_splits.record_due()
    with tx() as conn:
        assert one(conn, 'select excess_cents from stripe_splits where payment_id=%s', (sale.pid,))['excess_cents'] == 400
