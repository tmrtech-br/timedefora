"""Repasse ao proprietário: 24 horas após sessão sem problemas → pagamento manual → pago."""
from datetime import timedelta

import pytest
from psycopg.types.json import Jsonb

from app import worker
from app.core.db import one, tx

from conftest import enrollment_payload, admin_api, at, login, make_user, pay, reserve


def _real_sale(rid):
    """Marca proveniência real simulada apenas no banco descartável."""
    with tx() as conn:
        conn.execute("update payments set provider='mercadopago',provider_environment='live',created_at=%s where reservation_id=%s", (at(2, 8), rid))
        conn.execute("insert into global_settings(key,value) values ('payments_real_since',%s) on conflict (key) do update set value=excluded.value", (Jsonb(at(2, 7).isoformat()),))


def _console_do_dono(world, owner, with_destination=True):
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=%s, owner_review_status=%s, owner_approved_at=now() where id=%s',
                     (owner['id'], 'approved', world['console']['id']))
        conn.execute("""insert into owner_console_rates(console_id, min_minutes, max_minutes, rate_unit, rate_cents)
                        values (%s, 10, 60, 'minute', 100)""", (world['console']['id'],))
    api = login(owner)
    policy = api.get('/owner/terms').json()
    api.post('/owner/enrollment', json=enrollment_payload(policy))
    if with_destination:
        assert api.put('/owner/payout-destination', json={'kind': 'pix', 'pix_key': 'dono@exemplo.com', 'current_password': 'SenhaForte123'}).status_code == 200
    return api


@pytest.mark.parametrize('paid', [False, True])
def test_estorno_interno_de_excedente_preserva_repasse(world, freeze, paid):
    from app.core.db import insert
    from app.services import payments

    owner = make_user('dono_card427', roles=('client', 'owner'))
    _console_do_dono(world, owner)
    freeze(at(2, 8))
    player = login(make_user('jogador_card427'))
    rid = reserve(player, world, 10).json()['id']
    assert pay(player, rid).status_code == 200
    worker.tick()
    session = player.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).json()
    freeze(at(2, 8, 5))
    assert player.post(f"/sessions/{session['session_id']}/end").status_code == 200
    with tx() as conn:
        original = one(conn, 'select * from payments where reservation_id=%s', (rid,))
        settlement = one(conn, 'select * from owner_settlements where reservation_id=%s', (rid,))
        assert settlement['status'] == 'eligible' and settlement['owner_cents'] > 0
        if paid:
            conn.execute("update owner_settlements set status='paid' where id=%s", (settlement['id'],))
        extra = insert(conn, 'payments', dict(reservation_id=rid, user_id=original['user_id'],
            provider=original['provider'], method='card', status='pending', amount_cents=original['amount_cents'],
            idempotency_key=f'card427-{rid}', expires_at=original['expires_at']))
        payments.apply_status(conn, extra['id'], 'approved', 'webhook')
    payments.dispatch_refunds(extra['id'])
    with tx() as conn:
        assert one(conn, 'select status from refunds where payment_id=%s', (extra['id'],))['status'] == 'completed'
        after = one(conn, 'select status, owner_cents from owner_settlements where id=%s', (settlement['id'],))
        assert after == {'status': 'paid' if paid else 'eligible', 'owner_cents': settlement['owner_cents']}


def test_repasse_agendado_apos_sete_dias_e_pago_manual(world, freeze):
    owner = make_user('dono_repasse', roles=('client', 'owner'))
    dono = _console_do_dono(world, owner)
    freeze(at(2, 8, 0))
    player = login(make_user('jogador_repasse'))
    rid = reserve(player, world, 10).json()['id']
    assert pay(player, rid).status_code == 200
    _real_sale(rid)
    worker.tick()
    j = player.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).json()
    freeze(at(2, 8, 5))
    assert player.post(f"/sessions/{j['session_id']}/end").status_code == 200
    with tx() as conn:
        st = one(conn, 'select * from owner_settlements where reservation_id=%s', (rid,))
    assert st['status'] == 'eligible' and st['owner_cents'] > 0
    freeze(at(3, 8, 4))                                    # 23h59 depois: ainda não
    worker.tick()
    with tx() as conn:
        assert one(conn, 'select count(*) n from owner_payouts', ())['n'] == 0
    freeze(at(3, 8, 5))                                    # 24h: falta o prazo do pagamento
    worker.tick()
    with tx() as conn:
        assert one(conn, 'select count(*) n from owner_payouts', ())['n'] == 0
    freeze(at(9, 8))                                       # 7 dias após aprovação
    worker.tick()
    with tx() as conn:
        po = one(conn, 'select * from owner_payouts where settlement_id=%s', (st['id'],))
    assert po['status'] == 'awaiting_manual' and po['amount_cents'] == st['owner_cents'] and po['destination_kind'] == 'pix'
    admin, _ = admin_api('chefe_repasse')
    lst = admin.get('/admin/owner-payouts').json()
    assert lst[0]['destination']['pix_key'] == 'dono@exemplo.com'
    assert len(admin.get('/admin/owner-payouts?status=awaiting_manual&search=DONO&date_from=2026-12-02&date_to=2026-12-02').json()) == 1
    assert admin.get('/admin/owner-payouts?date_from=2026-12-03').json() == []
    assert admin.post(f"/admin/owner-payouts/{po['id']}/mark-paid", json={'proof_url': 'https://banco/comprovante', 'notes': 'Pix'}).status_code == 200
    with tx() as conn:
        assert one(conn, 'select status from owner_settlements where id=%s', (st['id'],))['status'] == 'paid'
    assert dono.get('/owner/payouts').json()[0]['status'] == 'paid'
    assert len(admin.get('/admin/owner-payouts?status=paid').json()) == 1
    assert admin.post(f"/admin/owner-payouts/{po['id']}/mark-paid", json={}).status_code == 409


def test_repasse_espera_destino_cadastrado(world, freeze):
    owner = make_user('dono_sem_pix', roles=('client', 'owner'))
    dono = _console_do_dono(world, owner, with_destination=False)
    freeze(at(2, 8, 0))
    player = login(make_user('jogador_sem_pix'))
    rid = reserve(player, world, 10).json()['id']
    pay(player, rid)
    _real_sale(rid)
    worker.tick()
    j = player.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).json()
    freeze(at(2, 8, 5))
    player.post(f"/sessions/{j['session_id']}/end")
    freeze(at(9, 8, 6))
    worker.tick()
    with tx() as conn:
        assert one(conn, 'select status from owner_payouts', ())['status'] == 'waiting_destination'
    dono.put('/owner/payout-destination', json={'kind': 'pix', 'pix_key': 'dono2@exemplo.com', 'current_password': 'SenhaForte123'})
    worker.tick()
    with tx() as conn:
        assert one(conn, 'select status from owner_payouts', ())['status'] == 'awaiting_manual'


def test_repasse_sandbox_paga_e_envia_email_da_venda(world, freeze):
    owner = make_user('dono_sandbox', roles=('client', 'owner'))
    _console_do_dono(world, owner)
    admin, _ = admin_api('chefe_sandbox')
    assert admin.put('/admin/settings/payout_provider', json={'value': 'sandbox', 'reason': 't'}).status_code == 200
    freeze(at(2, 8, 0))
    player = login(make_user('jogador_sandbox'))
    rid = reserve(player, world, 10).json()['id']
    assert pay(player, rid).status_code == 200
    _real_sale(rid)
    worker.tick()
    j = player.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).json()
    freeze(at(2, 8, 5))
    assert player.post(f"/sessions/{j['session_id']}/end").status_code == 200
    freeze(at(9, 8, 6))
    worker.tick()
    with tx() as conn:
        po = one(conn, 'select p.* from owner_payouts p join owner_settlements s on s.id=p.settlement_id where s.reservation_id=%s', (rid,))
        assert po['status'] == 'paid' and po['provider'] == 'sandbox' and po['provider_ref'].startswith('E')
        mail = one(conn, "select payload from notification_deliveries where event_code='owner_sale_completed' and user_id=%s", (owner['id'],))
    assert mail and mail['payload']['codigo'] and mail['payload']['valor'].startswith('R$')


def test_troca_do_destino_exige_senha_valida_chave_e_avisa_o_dono(world):
    owner = make_user('dono_destino', roles=('client', 'owner'))
    dono = _console_do_dono(world, owner, with_destination=False)
    pix = {'kind': 'pix', 'pix_key': 'dono@exemplo.com'}
    r = dono.put('/owner/payout-destination', json=pix)
    assert r.status_code == 403 and r.json()['code'] == 'invalid_password'
    r = dono.put('/owner/payout-destination', json={**pix, 'current_password': 'errada'})
    assert r.status_code == 403 and r.json()['code'] == 'invalid_password'
    r = dono.put('/owner/payout-destination', json={'kind': 'pix', 'pix_key': 'abcde', 'current_password': 'SenhaForte123'})
    assert r.status_code == 422 and r.json()['code'] == 'invalid_pix_key'
    with tx() as conn:
        assert one(conn, 'select count(*) n from owner_payout_destinations where user_id=%s', (owner['id'],))['n'] == 0
    r = dono.put('/owner/payout-destination', json={'kind': 'pix', 'pix_key': '123.456.789-09', 'current_password': 'SenhaForte123'})
    assert r.status_code == 200 and r.json()['masked'].endswith('09')
    with tx() as conn:
        assert one(conn, "select count(*) n from notification_deliveries where event_code='payout_destination_changed' and user_id=%s",
                   (owner['id'],))['n'] == 1

def _repasse_agendado(world, freeze, nome):
    owner = make_user(f'dono_{nome}', roles=('client', 'owner'))
    _console_do_dono(world, owner)
    freeze(at(2, 8, 0))
    player = login(make_user(f'jogador_{nome}'))
    rid = reserve(player, world, 10).json()['id']
    assert pay(player, rid).status_code == 200
    _real_sale(rid)
    worker.tick()
    j = player.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).json()
    freeze(at(2, 8, 5))
    assert player.post(f"/sessions/{j['session_id']}/end").status_code == 200
    freeze(at(9, 8, 6))
    worker.tick()
    with tx() as conn:
        st = one(conn, 'select * from owner_settlements where reservation_id=%s', (rid,))
        po = one(conn, 'select * from owner_payouts where settlement_id=%s', (st['id'],))
    assert po['status'] == 'awaiting_manual'
    return rid, st, po


def test_apuracao_reduzida_ajusta_repasse_e_nao_paga_valor_antigo(world, freeze):
    rid, st, po = _repasse_agendado(world, freeze, 'reduzida')
    admin, _ = admin_api('chefe_reduzida')
    novo = st['owner_cents'] - 1
    with tx() as conn:
        conn.execute('update owner_settlements set owner_cents=%s where id=%s', (novo, st['id']))
    r = admin.post(f"/admin/owner-payouts/{po['id']}/mark-paid", json={'notes': 'Pix'})
    assert r.status_code == 409 and r.json()['code'] == 'settlement_changed'
    worker.tick()
    with tx() as conn:
        atual = one(conn, 'select amount_cents, status from owner_payouts where id=%s', (po['id'],))
    assert atual['amount_cents'] == novo and atual['status'] == 'awaiting_manual'
    assert admin.post(f"/admin/owner-payouts/{po['id']}/mark-paid", json={'notes': 'Pix'}).status_code == 200


def test_apuracao_retida_cancela_repasse_e_reativa_quando_volta(world, freeze):
    rid, st, po = _repasse_agendado(world, freeze, 'retida')
    admin, _ = admin_api('chefe_retida')
    with tx() as conn:
        conn.execute("update owner_settlements set status='held' where id=%s", (st['id'],))
    worker.tick()
    with tx() as conn:
        assert one(conn, 'select status from owner_payouts where id=%s', (po['id'],))['status'] == 'cancelled'
    assert admin.post(f"/admin/owner-payouts/{po['id']}/mark-paid", json={}).status_code == 409
    with tx() as conn:
        conn.execute("update owner_settlements set status='eligible' where id=%s", (st['id'],))
    worker.tick()
    with tx() as conn:
        again = one(conn, 'select status, amount_cents from owner_payouts where id=%s', (po['id'],))
    assert again['status'] == 'awaiting_manual' and again['amount_cents'] == st['owner_cents']

def test_sandbox_recusado_e_ignorado_em_producao(world, monkeypatch):
    from app import config
    from app.services import owner_payouts
    admin, _ = admin_api('chefe_sandbox_prod')
    monkeypatch.setattr(config.settings, 'env', 'production', raising=False)
    assert config.settings.is_production
    r = admin.put('/admin/settings/payout_provider', json={'value': 'sandbox', 'reason': 't'})
    assert r.status_code == 422
    assert admin.put('/admin/settings/payout_provider', json={'value': 'manual', 'reason': 't'}).status_code == 200
    monkeypatch.setattr(config.settings, 'env', 'development', raising=False)
    assert admin.put('/admin/settings/payout_provider', json={'value': 'sandbox', 'reason': 't'}).status_code == 200
    monkeypatch.setattr(config.settings, 'env', 'production', raising=False)
    with tx() as conn:   # configuração já gravada como sandbox: o envio cai para manual
        assert owner_payouts.provider(conn).name == 'manual'
