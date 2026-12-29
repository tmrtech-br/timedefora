"""Card 597 (pacote 4b): baixa de divergência, resumo do lote e regras de horário."""
from datetime import timedelta

from app.core.db import all_, one, tx
from app.services import stripe_payouts, stripe_splits
from conftest import admin_api, make_user
from test_card597_lote import _items, _schedule, _set, sem_lotes_antigos  # noqa: F401 (fixture)
from test_card597_split import LATER, _account, _audit, _sale, _sql, connect  # noqa: F401 (fixture)
from test_card597_stripe import booking, use_stripe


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


def _second_owner(world, freeze, sale, monkeypatch):
    """Remarcação da venda em console de outro dono: segunda apuração na mesma cadeia."""
    other = make_user('dono_dois', roles=('client', 'owner'))
    use_stripe(sale.owner, sale.person, other, monkeypatch=monkeypatch)
    buyer, _, rid = booking(world, freeze, 'cliente_remarcado')
    _sql('update reservations set rescheduled_from=%s where id=%s', sale.rid, rid)
    _sql("""insert into game_sessions select (jsonb_populate_record(null::game_sessions,
              to_jsonb(g) || jsonb_build_object('id', gen_random_uuid(), 'reservation_id', %s::text))).*
              from game_sessions g where g.reservation_id=%s""", rid, sale.rid)
    _sql("""insert into owner_settlements(session_id, reservation_id, owner_user_id, base_cents, owner_share_bps,
              owner_cents, status) select id, reservation_id, %s, 900, 3000, 270, 'eligible'
              from game_sessions where reservation_id=%s""", other['id'], rid)
    _sql('''insert into consoles select (jsonb_populate_record(null::consoles, to_jsonb(c) || jsonb_build_object(
              'id', gen_random_uuid(), 'code', 'C-DONO2', 'is_published', false, 'owner_user_id', %s::text))).*
              from consoles c where c.owner_user_id=%s''', other['id'], sale.owner['id'])
    freeze(LATER)
    return other


def test_donos_diferentes_cada_um_ve_so_o_seu(world, freeze, connect, monkeypatch):
    sale = _ready(world, freeze, connect, monkeypatch)
    other = _second_owner(world, freeze, sale, monkeypatch)
    _schedule(LATER)
    stripe_payouts.run_due()
    assert connect.posts() == []
    held = {str(s['user_id']): s['payload']['retido'] for s in _summaries()}
    assert held[str(sale.owner['id'])] == 'R$ 3,00' and held[str(other['id'])] == 'R$ 2,70'
    assert 'donos diferentes' in _summaries()[0]['payload']['motivo']
    with tx() as conn:
        row = next(r for r in stripe_splits.admin_listing(conn) if r['payment_id'] == sale.pid)
    assert sorted(o['cents'] for o in row['owners']) == [270, 300]


def test_baixa_recusada_para_admin_e_com_envio_em_curso_e_parcial_auditada(world, freeze, connect, monkeypatch):
    sale = _ready(world, freeze, connect, monkeypatch)
    connect.fail = 'lost'
    stripe_splits.transfer(sale.pid, None, 'repasse')
    connect.fail = None
    wrong = next(t for t in connect.transfers if t['amount'] == 100)
    wrong.update(amount=90, amount_reversed=0, reversed=False)
    stripe_splits._reconcile(sale.pid, None, 'conferência')
    real = connect.__class__.__call__

    def with_get(self, method, url, **kw):
        if method == 'GET' and url.endswith('/transfers/' + wrong['id']):
            return self._ok(wrong)
        return real(self, method, url, **kw)

    monkeypatch.setattr(connect.__class__, '__call__', with_get)
    url = f"/admin/stripe-splits/{sale.pid}/divergences/{wrong['id']}/resolve"
    ordinary, _ = admin_api('admin_baixa', role='admin')
    assert ordinary.post(url, json={'reason': 'Sem permissão'}).status_code == 403
    wrong['amount_reversed'] = 40
    assert sale.boss.post(url, json={'reason': 'Reversão parcial'}).status_code == 409
    assert [a['details']['amount_cents'] for a in _audit('payment.stripe_divergence_reduced')] == [50]
    wrong.update(amount_reversed=90, reversed=True)
    _sql("update stripe_transfers set claimed_at=%s where payment_id=%s and status='sending'", LATER, sale.pid)
    assert sale.boss.post(url, json={'reason': 'Envio em curso'}).status_code == 409
    freeze(LATER + timedelta(minutes=6))
    assert sale.boss.post(url, json={'reason': 'Revertida'}).status_code == 200
    keys = [c.headers['Idempotency-Key'] for c in connect.posts()]
    stripe_splits.transfer(sale.pid, None, 'reenvio')
    assert connect.posts()[-1].headers['Idempotency-Key'] not in keys


def test_salvar_o_mesmo_horario_nao_conta_como_mudanca(world, freeze, connect, monkeypatch):
    boss, _ = admin_api('chefe_mesmo')
    def marker():
        with tx() as conn:
            return one(conn, "select value from global_settings where key='stripe_payout_since'")
    assert boss.put('/admin/settings/stripe_payout_hour', json={'value': 9, 'reason': 'Teste do dono'}).status_code == 200
    first = marker()
    freeze(LATER)
    boss2, _ = admin_api('chefe_mesmo2')
    assert boss2.put('/admin/settings/stripe_payout_hour', json={'value': 9, 'reason': 'Teste do dono'}).status_code == 200
    assert marker() == first
