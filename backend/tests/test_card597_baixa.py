"""Card 597 (pacote 4b): baixa de divergência, resumo do lote e regras de horário."""
from datetime import timedelta

from app.core.db import all_, one, tx
from app.services import stripe_payouts, stripe_splits
from conftest import admin_api
from test_card597_lote import _items, _schedule, _set, sem_lotes_antigos  # noqa: F401 (fixture)
from test_card597_split import LATER, _account, _audit, _sale, _sql, connect  # noqa: F401 (fixture)


def _ready(world, freeze, connect, monkeypatch, streamer='active'):
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    _account(sale.person, connect, streamer)
    return sale


def _summaries():
    with tx() as conn:
        return all_(conn, """select user_id, payload from notification_deliveries
                              where event_code='stripe_payout_summary' and channel='email' """)


def test_baixa_so_depois_de_revertida(world, freeze, connect, monkeypatch):
    sale = _ready(world, freeze, connect, monkeypatch)
    stripe_splits.transfer(sale.pid, None, 'repasse')
    twin = dict(connect.transfers[0], id='tr_dobro', amount_reversed=0, reversed=False)
    connect.transfers.append(twin)
    stripe_splits.transfer(sale.pid, None, 'conferir')
    real = connect.__class__.__call__

    def with_get(self, method, url, **kw):
        if method == 'GET' and url.endswith('/transfers/tr_dobro'):
            return self._ok(twin)
        return real(self, method, url, **kw)

    monkeypatch.setattr(connect.__class__, '__call__', with_get)
    url = f'/admin/stripe-splits/{sale.pid}/divergences/tr_dobro/resolve'
    assert sale.boss.post(url, json={'reason': 'Ainda não revertida'}).status_code == 409
    twin['reversed'] = True
    assert sale.boss.post(url, json={'reason': '     '}).status_code == 422
    r = sale.boss.post(url, json={'reason': 'Revertida no painel'})
    assert r.status_code == 200, r.text
    with tx() as conn:
        assert one(conn, 'select excess_cents from stripe_splits where payment_id=%s', (sale.pid,))['excess_cents'] == 0
    assert [a['reason'] for a in _audit('payment.stripe_divergence_resolved')] == ['Revertida no painel']
    assert sale.boss.post(url, json={'reason': 'De novo'}).status_code == 404


def test_resumo_inclui_venda_retida_sem_transferencia(world, freeze, connect, monkeypatch):
    sale = _ready(world, freeze, connect, monkeypatch)
    _sql("update owner_settlements set status='held' where reservation_id=%s", sale.rid)
    _schedule(LATER)
    stripe_payouts.run_due()
    assert [i['status'] for i in _items()] == ['held'] and connect.posts() == []
    held = {str(s['user_id']): s['payload']['retido'] for s in _summaries()}
    assert held.get(str(sale.person['id'])) == 'R$ 1,00'


def test_envio_pelo_botao_entra_no_resumo_do_lote_aberto(world, freeze, connect, monkeypatch):
    sale = _ready(world, freeze, connect, monkeypatch)
    _schedule(LATER)
    connect.fail = 'refused'
    stripe_payouts.run_due()
    connect.fail = None
    stripe_splits.transfer(sale.pid, None, 'pelo botão')
    stripe_payouts.run_due()
    assert [i['status'] for i in _items()] == ['sent']
    assert sorted(s['payload']['enviado'] for s in _summaries()) == ['R$ 1,00', 'R$ 3,00']


def test_mudar_para_horario_passado_nao_dispara(world, freeze, connect, monkeypatch):
    sale = _ready(world, freeze, connect, monkeypatch)
    boss, _ = admin_api('chefe_horario')
    target = (LATER - timedelta(days=1)).astimezone(stripe_payouts.TZ)
    for key, value in (('stripe_payout_weekday', target.weekday()), ('stripe_payout_hour', target.hour)):
        assert boss.put(f'/admin/settings/{key}', json={'value': value, 'reason': 'Teste do dono'}).status_code == 200
    assert stripe_payouts.run_due() == 0 and connect.posts() == []
    now = LATER.astimezone(stripe_payouts.TZ)             # hora atual dispara
    for key, value in (('stripe_payout_weekday', now.weekday()), ('stripe_payout_hour', now.hour)):
        assert boss.put(f'/admin/settings/{key}', json={'value': value, 'reason': 'Teste do dono'}).status_code == 200
    assert stripe_payouts.run_due() == 1


def test_lote_interrompido_e_retomado(world, freeze, connect, monkeypatch):
    sale = _ready(world, freeze, connect, monkeypatch)
    _schedule(LATER)
    connect.fail = 'refused'
    stripe_payouts.run_due()
    connect.fail = None
    freeze(LATER + timedelta(days=3))                     # API fora
    assert stripe_payouts.run_due() == 1
    assert [i['status'] for i in _items()] == ['sent'] and len(_audit('payment.stripe_batch_finished')) == 1


def test_no_maximo_um_lote_por_semana(world, freeze, connect, monkeypatch):
    sale = _ready(world, freeze, connect, monkeypatch, 'restricted')
    _schedule(LATER)
    assert stripe_payouts.run_due() == 1
    freeze(LATER + timedelta(days=2))
    _schedule(LATER + timedelta(days=2))
    assert stripe_payouts.run_due() == 0
