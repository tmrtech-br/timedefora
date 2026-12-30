"""Card 603: agregação de vendas, comissão e lucro por streamer (somente leitura)."""
from app.core.db import tx

from conftest import admin_api, at, login, make_user
from test_card499_streamers import _buy, _play, _reschedule_and_play, _setup
from test_card503_a2_sem_financeiro import _sem_financeiro
from test_repasses import _real_sale

URL = '/admin/streamers/sales-summary'


def _summary(api, view='real', first=1, last=3):
    r = api.get(URL, params={'date_from': at(first, 0).isoformat(), 'date_to': at(last, 23).isoformat(), 'view': view})
    assert r.status_code == 200, r.text
    return r.json()


def _approved(rid):
    with tx() as conn:
        conn.execute('update payments set approved_at=%s where reservation_id=%s', (at(2, 8), rid))


def test_lucro_e_liquido_menos_comissao_menos_proprietario(world, freeze):
    admin, streamer = _setup(world, freeze, owned=True)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    _real_sale(rid)
    _approved(rid)
    with tx() as conn:
        paid = conn.execute('select amount_cents from payments where reservation_id=%s', (rid,)).fetchone()
        owner = conn.execute('select owner_cents from owner_settlements where reservation_id=%s', (rid,)).fetchone()
        comm = conn.execute('select amount_cents from streamer_commissions where reservation_id=%s', (rid,)).fetchone()
    out = _summary(admin)
    item = out['items'][0]
    assert item['streamer_id'] == streamer['id'] and item['coupon_code'] == 'FULANA10' and item['sales_count'] == 1
    assert item['net_paid_cents'] == paid['amount_cents'] == 900
    assert item['commission_cents'] == item['commission_due_cents'] == comm['amount_cents'] == 100
    assert item['owner_share_cents'] == owner['owner_cents'] > 0
    assert item['profit_cents'] == 900 - 100 - owner['owner_cents']
    assert out['totals']['profit_cents'] == item['profit_cents'] and out['totals']['streamers_count'] == 1
    assert 'Lucro Time de Fora' in out['formula'] and 'sem as taxas' in out['note']


def test_venda_ainda_nao_jogada_entra_como_prevista(world, freeze):
    admin, _ = _setup(world, freeze, owned=True)
    player, rid, _ = _buy(world, freeze)
    _real_sale(rid)
    _approved(rid)
    before = _summary(admin)['items'][0]
    assert before['commission_forecast_cents'] == before['commission_cents'] == 100
    assert before['owner_share_cents'] > 0
    _play(freeze, player, rid)
    after = _summary(admin)['items'][0]
    assert after['commission_forecast_cents'] == 0
    assert after['profit_cents'] == before['profit_cents']


def test_origem_periodo_e_reembolso(world, freeze):
    admin, _ = _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    _approved(rid)
    assert _summary(admin)['items'] == []                       # pagamento simulado não é real
    assert _summary(admin, view='test')['totals']['net_paid_cents'] == 2700          # pacote R$ 30,00 - 10%
    _real_sale(rid)
    assert _summary(admin, view='test')['items'] == []
    assert _summary(admin, first=3, last=4)['items'] == []      # fora do período
    with tx() as conn:
        conn.execute("""insert into refunds(payment_id, reservation_id, amount_cents, reason, status, completed_at)
                        select id, reservation_id, 300, 'teste', 'completed', now() from payments
                        where reservation_id=%s""", (rid,))
    assert _summary(admin)['totals']['net_paid_cents'] == 2400


def test_sem_permissao_de_dinheiro_e_sem_login(world, freeze):
    _, _ = _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    _real_sale(rid)
    _approved(rid)
    query = {'date_from': at(1, 0).isoformat(), 'date_to': at(3, 0).isoformat()}
    assert login(make_user('curioso')).get(URL, params=query).status_code == 403
    admin, _ = admin_api('chefe2')
    r = admin.get(URL, params={'date_from': at(3, 0).isoformat(), 'date_to': at(1, 0).isoformat()})
    assert (r.status_code, r.json()['code']) == (400, 'invalid_range')


def test_remarcada_antes_de_jogar_nao_preve_parte_do_proprietario(world, freeze):
    admin, _ = _setup(world, freeze, owned=True)
    player, rid, _ = _buy(world, freeze)
    _real_sale(rid)
    _approved(rid)
    with tx() as conn:
        conn.execute("update reservations set status='needs_resolution' where id=%s", (rid,))
    freeze(at(2, 8, 15))
    assert player.post(f'/reservations/{rid}/reschedule', json={}).status_code in (200, 201)
    before = _summary(admin)['items'][0]
    assert (before['owner_share_cents'], before['commission_forecast_cents']) == (0, 100)
    assert before['profit_cents'] == 800


def test_admin_sem_financeiro_leva_403_e_periodo_e_validado(world, freeze):
    admin, _ = _setup(world, freeze)
    query = {'date_from': at(1, 0).isoformat(), 'date_to': at(3, 0).isoformat()}
    assert _sem_financeiro('admin_sem603', 'admin').get(URL, params=query).status_code == 403
    mixed = admin.get(URL, params={**query, 'date_to': '2026-12-03T00:00:00'})
    assert mixed.status_code == 422, mixed.text
    long = admin.get(URL, params={'date_from': at(1, 0, year=2025).isoformat(), 'date_to': at(3, 0).isoformat()})
    assert (long.status_code, long.json()['code']) == (422, 'range_too_long'), long.text
