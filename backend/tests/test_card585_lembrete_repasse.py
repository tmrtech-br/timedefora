"""Card 585: o lembrete de repasse conta só o que já pode ser pago, por faixa de tempo, para quem tem Financeiro."""
import json
from datetime import timedelta

from app.core.db import all_, one, tx
from app.services import owner_payouts

from conftest import admin_api, at, login, make_user, pay, reserve
from test_card499_streamers import _buy, _play, _setup
from test_repasses import _console_do_dono, _real_sale

URL = '/admin/payout-reminder'
EMPTY = {'count': 0, 'cents': 0}
NOTHING = {'level': None, 'minutes_left': None, 'owners': EMPTY, 'streamers': EMPTY}


def _sale(world, freeze, *, real=True):
    """Venda com proprietário e streamer, jogada em 02/12 por volta das 8h; repasse agendado só depois de 24 h."""
    admin, streamer = _setup(world, freeze, owned=True)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    if real:
        _real_sale(rid)
    # Pagamento aprovado há mais de 7 dias: aqui o que se mede são as faixas contadas do fim da sessão.
    _sql("update payments set approved_at = approved_at - interval '10 days' where reservation_id=%s", rid)
    return admin, streamer, rid


def _schedule():
    with tx() as conn:
        owner_payouts.schedule_due(conn)
        owner_payouts.dispatch(conn)


def _summary(api):
    r = api.get(URL)
    assert r.status_code == 200, r.text
    return r.json()


def _sql(query, *args):
    with tx() as conn:
        conn.execute(query, args)


def test_faixas_de_24_e_36_horas_e_some_quando_pago(world, freeze):
    admin, streamer, _ = _sale(world, freeze)
    freeze(at(3, 7, 30))  # menos de 24 h do fim da sessão
    _schedule()
    assert _summary(admin) == NOTHING

    freeze(at(3, 9))
    _schedule()
    data = _summary(admin)
    assert data['level'] == 'due'
    assert data['owners'] == {'count': 1, 'cents': 300} and data['streamers'] == {'count': 1, 'cents': 100}

    with tx() as conn:
        ended = one(conn, 'select s.ended_at from game_sessions s join owner_settlements st on st.session_id=s.id')['ended_at']
    for hours, left in ((30, 18 * 60), (40, 8 * 60), (47.5, 30), (51, -3 * 60)):  # prazo: 48 h após o fim
        freeze(ended + timedelta(hours=hours))
        assert _summary(admin)['minutes_left'] == left

    freeze(at(3, 21))
    assert _summary(admin)['level'] == 'urgent'

    with tx() as conn:
        pid = one(conn, 'select id from owner_payouts')['id']
    assert admin.post(f'/admin/owner-payouts/{pid}/mark-paid', json={}).status_code == 200
    data = _summary(admin)
    assert data['level'] == 'urgent' and data['owners'] == EMPTY and data['streamers']['count'] == 1
    r = admin.post(f"/admin/streamers/{streamer['id']}/payouts",
                   json={'expected_amount_cents': 100, 'expected_pix_updated_at': admin.get(f"/admin/streamers/{streamer['id']}").json()['pix_updated_at'], 'idempotency_key': 'lembrete-0001'})
    assert r.status_code == 201, r.text
    assert _summary(admin) == NOTHING


def test_streamer_so_entra_no_lembrete_depois_de_7_dias(world, freeze):
    admin, streamer = _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    _real_sale(rid)
    freeze(at(8, 9))
    assert _summary(admin) == NOTHING
    freeze(at(9, 9))
    data = _summary(admin)
    # O atraso conta de quando a comissão pôde ser paga, não do fim da sessão: nada de urgência imediata.
    assert data['streamers'] == {'count': 1, 'cents': 300} and data['level'] == 'due'
    assert data['minutes_left'] == 23 * 60


def test_origem_de_teste_nunca_conta(world, freeze):
    admin, _, _ = _sale(world, freeze, real=False)
    freeze(at(3, 21))
    _schedule()
    assert _summary(admin) == NOTHING


def test_retida_estornada_ou_sem_destino_nao_conta(world, freeze):
    admin, streamer, rid = _sale(world, freeze)
    freeze(at(3, 9))
    _schedule()
    assert _summary(admin)['level'] == 'due'

    _sql("update owner_settlements set status='held' where reservation_id=%s", rid)  # incidente, estorno em análise
    _sql("update streamer_commissions set status='held' where reservation_id=%s", rid)
    assert _summary(admin)['level'] is None
    _sql("update owner_settlements set status='eligible' where reservation_id=%s", rid)
    _sql("update streamer_commissions set status='eligible' where reservation_id=%s", rid)

    _sql("update payments set status='refunded' where reservation_id=%s", rid)
    assert _summary(admin)['level'] is None
    _sql("update payments set status='approved' where reservation_id=%s", rid)

    with tx() as conn:
        saved = all_(conn, 'select * from owner_payout_destinations')
    _sql('delete from owner_payout_destinations')
    _sql('update streamers set destination_enc=null, destination_masked=null, pix_key_type=null where id=%s', streamer['id'])
    assert saved and _summary(admin)['level'] is None


def test_so_quem_tem_financeiro_ve(world, freeze):
    admin, _, _ = _sale(world, freeze)
    freeze(at(3, 9))
    _schedule()
    operator, _ = admin_api('operador_585', role='operator')
    assert operator.get(URL).status_code == 403
    limited, user = admin_api('sem_financeiro_585', role='admin')
    _sql('insert into user_permissions(user_id, overrides) values (%s, %s::jsonb)', user['id'], json.dumps({'menu:financeiro': False}))
    assert limited.get(URL).status_code == 403
    allowed, _ = admin_api('com_financeiro_585', role='admin')
    assert _summary(allowed)['level'] == 'due'


def test_sem_menu_repasses_nao_ve_valor_dos_proprietarios(world, freeze):
    _sale(world, freeze)
    freeze(at(3, 9))
    _schedule()
    limited, user = admin_api('sem_repasses_585', role='admin')
    _sql('insert into user_permissions(user_id, overrides) values (%s, %s::jsonb)', user['id'], json.dumps({'menu:repasses': False}))
    data = _summary(limited)
    assert data['level'] == 'due' and data['owners'] == EMPTY
    assert data['streamers'] == {'count': 1, 'cents': 100}
