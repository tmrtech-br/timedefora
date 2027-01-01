"""Card 475: estorno total com partida conectada encerra a sessão após 1 minuto."""
from datetime import timedelta
from uuid import uuid4

import pytest

from app import worker
from app.core.db import one, tx
from app.core.errors import AppError
from app.services import forced_end, payments, sessions

from conftest import admin_api, at, login, make_user, pay, reserve

T0 = at(2, 9, 1)


def _seg(n):
    return T0 + timedelta(seconds=n)


def _jogando(world, freeze, nome):
    """Reserva paga das 9h com o jogador conectado às 9h01."""
    freeze(at(2, 7))
    api = login(make_user(nome))
    r = reserve(api, world, 30, mode='scheduled', start_at=at(2, 9))
    assert r.status_code == 201, r.text
    rid = r.json()['id']
    assert pay(api, rid).status_code == 200
    with tx() as conn:
        p = one(conn, 'select * from payments where reservation_id=%s', (rid,))
    freeze(T0)
    r = api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert r.status_code == 200, r.text
    return api, rid, p, r.json()


def _estorna(adm, p, cents=None, confirm=True, **extra):
    return adm.post(f"/admin/payments/{p['id']}/refund", json={
        'amount_cents': cents or p['amount_cents'], 'reason': 'Estorno em teste', 'confirm_active_session': confirm, **extra})


def _sessao(rid):
    with tx() as conn:
        return one(conn, '''select s.*, r.status reservation_status from game_sessions s
                            join reservations r on r.id=s.reservation_id where r.id=%s''', (rid,))


def _conta(sql, *params):
    with tx() as conn:
        return one(conn, sql, params)['n']


def _token_ok(entrada):
    with tx() as conn:
        sessions._token_session(conn, entrada['session_id'], entrada['input_token'])


def test_total_agenda_um_minuto_e_encerra(world, freeze):
    api, rid, p, entrada = _jogando(world, freeze, 'fe_total')
    adm, _ = admin_api()
    assert _estorna(adm, p).status_code == 200
    assert _sessao(rid)['forced_end_at'] == _seg(60)
    state = api.get(f"/sessions/{entrada['session_id']}").json()
    assert state['forced_end_cause'] == 'refund' and state['forced_end_at']

    freeze(_seg(59))
    worker.tick()
    assert _sessao(rid)['status'] == 'active'
    _token_ok(entrada)

    freeze(_seg(60))
    with pytest.raises(AppError) as recusado:       # antes mesmo de o worker passar
        _token_ok(entrada)
    assert recusado.value.code == 'input_revoked'
    assert api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).status_code == 403

    worker.tick()
    s = _sessao(rid)
    assert (s['status'], s['end_reason'], s['reservation_status']) == ('ended', 'admin', 'completed')
    state = api.get(f"/sessions/{entrada['session_id']}").json()
    assert state['forced_end_cause'] == 'refund'
    assert _conta("""select count(*) n from notifications where user_id=%s and event_code='session_ended'
                     and body like %s""", p['user_id'], '%pagamento estornado%') == 1
    for acao in ('session.refund_end_scheduled', 'payment.reversed_active_session'):
        assert _conta('select count(*) n from audit_logs where action=%s and record_id::text in (%s,%s)',
                      acao, str(s['id']), str(p['id'])) == 1, acao


def test_painel_sem_confirmacao_recusa_e_nao_cria_estorno(world, freeze):
    _, rid, p, _ = _jogando(world, freeze, 'fe_409')
    adm, _ = admin_api()
    r = _estorna(adm, p, confirm=False)
    assert r.status_code == 409 and r.json()['code'] == 'active_session_confirmation_required', r.text
    assert r.json()['session']['code']
    assert _conta('select count(*) n from refunds where payment_id=%s', p['id']) == 0
    assert _sessao(rid)['forced_end_at'] is None
    linha = next(x for x in adm.get('/admin/payments?view=test').json() + adm.get('/admin/payments').json()
                 if x['id'] == str(p['id']))
    assert linha['live_session']['console_name'] and linha['refunded_cents'] == 0


def test_parcial_nao_agenda_e_parciais_que_completam_agendam(world, freeze):
    _, rid, p, _ = _jogando(world, freeze, 'fe_parcial')
    adm, _ = admin_api()
    metade = p['amount_cents'] // 2
    assert _estorna(adm, p, metade, confirm=False).status_code == 200
    assert _sessao(rid)['forced_end_at'] is None
    resto = p['amount_cents'] - metade
    r = _estorna(adm, p, resto, confirm=False)
    assert r.status_code == 409, r.text
    assert _estorna(adm, p, resto).status_code == 200
    assert _sessao(rid)['forced_end_at'] == _seg(60)


def test_pagamento_duplicado_nao_agenda(world, freeze):
    _, rid, p, _ = _jogando(world, freeze, 'fe_dup')
    with tx() as conn:
        dup = one(conn, """insert into payments(reservation_id,user_id,provider,method,status,amount_cents,currency,
                              idempotency_key,provider_payment_id,is_duplicate)
                           select reservation_id,user_id,provider,method,'approved',amount_cents,currency,
                              idempotency_key||'-dup','sim-dup',true from payments where id=%s returning *""", (p['id'],))
        payments.create_refund(conn, dup['id'], dup['amount_cents'], 'Pagamento duplicado', None)
    assert _sessao(rid)['forced_end_at'] is None


def test_repeticao_e_aviso_do_provedor_nao_reiniciam_o_prazo(world, freeze):
    _, rid, p, _ = _jogando(world, freeze, 'fe_repete')
    adm, _ = admin_api()
    assert _estorna(adm, p).status_code == 200
    freeze(_seg(30))
    assert _estorna(adm, p).status_code >= 400          # já reembolsado: nenhum segundo estorno
    for _ in range(2):
        with tx() as conn:
            payments.apply_status(conn, p['id'], 'refunded', 'webhook')
    assert _sessao(rid)['forced_end_at'] == _seg(60)
    assert _conta('select count(*) n from refunds where payment_id=%s', p['id']) == 1
    assert _conta("""select count(*) n from session_events where session_id=%s
                     and event_type='refund_end_scheduled'""", _sessao(rid)['id']) == 1


@pytest.mark.parametrize('status,causa', [('refunded', 'refund'), ('charged_back', 'chargeback')])
def test_reversao_do_provedor_encerra(world, freeze, status, causa):
    api, rid, p, entrada = _jogando(world, freeze, 'fe_prov_' + causa)
    with tx() as conn:
        payments.apply_status(conn, p['id'], status, 'webhook')
    assert _sessao(rid)['forced_end_at'] == _seg(60)
    assert api.get(f"/sessions/{entrada['session_id']}").json()['forced_end_cause'] == causa
    freeze(_seg(61))
    worker.tick()
    assert _sessao(rid)['status'] == 'ended'


def test_incidente_exige_confirmacao_e_encerra(world, freeze):
    _, rid, p, _ = _jogando(world, freeze, 'fe_incid')
    adm, _ = admin_api()
    r = adm.post('/admin/incidents', json={'reservation_id': rid, 'description': 'Falha de stream em teste'})
    assert r.status_code == 201, r.text
    iid = r.json()['id']
    r = adm.post(f'/admin/incidents/{iid}/resolve', json={'compensation': 'refund'})
    assert r.status_code == 409 and r.json()['code'] == 'active_session_confirmation_required', r.text
    assert _conta('select count(*) n from refunds where payment_id=%s', p['id']) == 0
    r = adm.post(f'/admin/incidents/{iid}/resolve', json={'compensation': 'refund', 'confirm_active_session': True})
    assert r.status_code == 200 and r.json()['ok'], r.text
    assert _sessao(rid)['forced_end_at'] == _seg(60)


def test_recusa_do_provedor_nao_agenda_e_nova_tentativa_agenda(world, freeze, monkeypatch):
    # Card 483: sem confirmação do provedor não há prazo, então a recusa não tem o que cancelar.
    api, rid, p, entrada = _jogando(world, freeze, 'fe_recusa')
    real = payments.get_provider

    class Recusa:
        def refund(self, *args):
            raise AppError(502, 'mp_refund_error', 'Estorno recusado em teste.')

    monkeypatch.setattr(payments, 'get_provider', lambda *a, **kw: Recusa())
    adm, _ = admin_api()
    r = _estorna(adm, p)
    assert r.status_code == 200 and r.json()['status'] == 'failed', r.text
    assert _sessao(rid)['forced_end_at'] is None
    assert api.get(f"/sessions/{entrada['session_id']}").json()['forced_end_at'] is None
    freeze(_seg(61))
    worker.tick()
    assert _sessao(rid)['status'] == 'active'
    monkeypatch.setattr(payments, 'get_provider', real)
    assert _estorna(adm, p).status_code == 409  # sem vínculo explícito, a tentativa é ambígua
    retry = _estorna(adm, p, obligation_id=r.json()['obligation_id'], intent_id=str(uuid4()))
    assert retry.status_code == 200 and retry.json()['status'] == 'completed', retry.text
    assert _sessao(rid)['forced_end_at'] == _seg(121)


def test_prazo_vencido_com_api_parada_encerra_no_primeiro_ciclo(world, freeze):
    _, rid, p, _ = _jogando(world, freeze, 'fe_reinicio')
    adm, _ = admin_api()
    assert _estorna(adm, p).status_code == 200
    forced_end._next_deadline = None                     # processo novo: nada em memória
    freeze(_seg(600))
    worker.tick()
    assert _sessao(rid)['status'] == 'ended'


def test_worker_nao_espera_alem_do_prazo(world, freeze):
    _, _, p, _ = _jogando(world, freeze, 'fe_espera')
    adm, _ = admin_api()
    forced_end.wake.clear()
    assert _estorna(adm, p).status_code == 200
    assert forced_end.wake.is_set()
    freeze(_seg(55))
    worker.tick()
    assert forced_end.wait_seconds(15) == 5


def test_console_fora_do_ar_nao_pausa_o_prazo(world, freeze):
    _, rid, p, _ = _jogando(world, freeze, 'fe_caido')
    adm, _ = admin_api()
    assert _estorna(adm, p).status_code == 200
    with tx() as conn:
        conn.execute('update game_sessions set console_down_since=%s, console_reconnect_deadline=%s where reservation_id=%s',
                     (_seg(10), _seg(900), rid))
    freeze(_seg(61))
    worker.tick()
    assert _sessao(rid)['status'] == 'ended'


def test_jogador_encerra_antes(world, freeze):
    api, rid, p, entrada = _jogando(world, freeze, 'fe_saiu')
    adm, _ = admin_api()
    assert _estorna(adm, p).status_code == 200
    freeze(_seg(20))
    assert api.post(f"/sessions/{entrada['session_id']}/end").status_code == 200
    freeze(_seg(90))
    worker.tick()
    s = _sessao(rid)
    assert (s['status'], s['end_reason']) == ('ended', 'user_ended')
    assert api.get(f"/sessions/{entrada['session_id']}").json()['forced_end_at'] is None


def test_sair_nao_para_a_contagem_e_pode_voltar_dentro_do_minuto(world, freeze):
    api, rid, p, entrada = _jogando(world, freeze, 'fe_volta')
    adm, _ = admin_api()
    assert _estorna(adm, p).status_code == 200
    assert api.post(f"/sessions/{entrada['session_id']}/disconnect").status_code == 200
    freeze(_seg(40))
    assert api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).status_code == 200
    assert _sessao(rid)['forced_end_at'] == _seg(60)
    freeze(_seg(61))
    worker.tick()
    assert api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).status_code == 403


def test_proxima_reserva_da_fila_entra_depois(world, freeze):
    _, rid, p, _ = _jogando(world, freeze, 'fe_fila')
    outro = login(make_user('fe_fila_prox'))
    r = reserve(outro, world, 10, mode='scheduled', start_at=at(2, 9, 40))
    assert r.status_code == 201, r.text
    proxima = r.json()['id']
    assert pay(outro, proxima).status_code == 200
    adm, _ = admin_api()
    assert _estorna(adm, p).status_code == 200
    freeze(_seg(61))
    worker.tick()
    assert _sessao(rid)['status'] == 'ended'
    freeze(at(2, 9, 41))
    worker.tick()
    r = outro.post(f'/reservations/{proxima}/join', json={'input_device': 'gamepad'})
    assert r.status_code == 200, r.text
    assert _sessao(proxima)['forced_end_at'] is None
