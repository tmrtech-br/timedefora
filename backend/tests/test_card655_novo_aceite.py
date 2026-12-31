"""Card 655: sem aceite não há reserva, pagamento, remarcação nem entrada; sessão em andamento segue."""
from datetime import timedelta

import pytest

from app.core.db import all_, one, tx
from app.core import timeutil
from app.services import legal
from conftest import Api, accept_payload, admin_api, at, login, make_user, pay, reserve
from test_card422_direct_sale import agent, finish, refunds_of, waiting_session  # noqa: F401
from test_turn import cloud  # noqa: F401

@pytest.fixture(autouse=True)
def _restore_policies():
    """policy_documents não é limpa entre testes: desfaz as versões publicadas aqui."""
    with tx() as conn:
        current = [r['id'] for r in all_(conn, 'select id from policy_documents where is_current')]
    yield
    with tx() as conn:
        conn.execute("""delete from policy_acceptances where policy_id in
                        (select id from policy_documents where version like '655.%%')""")
        conn.execute("delete from policy_documents where version like '655.%%'")
        conn.execute('update policy_documents set is_current=true where id = any(%s)', (current,))


def _publish(kind: str, version: str) -> None:
    with tx() as conn:
        old = one(conn, 'select title, body from policy_documents where kind=%s and is_current', (kind,))
        conn.execute('update policy_documents set is_current=false where kind=%s', (kind,))
        conn.execute('''insert into policy_documents(kind, version, title, body, is_current, published_at)
            values (%s, %s, %s, %s, true, now())''', (kind, version, old['title'], old['body']))


def _rows(user_id):
    with tx() as conn:
        return all_(conn, '''select d.kind, d.version, a.context, a.ip, a.accepted_at, a.details
                             from policy_acceptances a join policy_documents d on d.id=a.policy_id
                             where a.user_id=%s and a.context='update' order by d.kind''', (user_id,))


def test_conta_com_senha_reaceita_os_tres_documentos(world, freeze):
    freeze(at(2, 8))
    user = make_user('senha655')
    api = login(user)
    assert api.get('/me').json()['terms_pending'] is False
    _publish('terms', '655.1')
    _publish('cancellation', '655.1')

    me = api.get('/me').json()
    assert me['terms_pending'] is True and me['active_session'] is False
    blocked = reserve(api, world, 10)
    assert blocked.status_code == 403 and blocked.json()['code'] == 'terms_required'
    assert api.get('/me/reservations').status_code == 200
    assert api.get('/me/deletion-eligibility').status_code == 200

    assert api.post('/me/accept-terms', json=accept_payload(api)).status_code == 200
    rows = _rows(user['id'])
    # privacidade não mudou: o aceite anterior continua valendo e não é duplicado
    assert [(r['kind'], r['version']) for r in rows] == [('cancellation', '655.1'), ('terms', '655.1')]
    for row in rows:
        assert row['ip'] and row['accepted_at']
        assert row['details']['body'] and row['details']['text_hash'] and row['details']['version'] == '655.1'
    assert api.get('/me').json()['terms_pending'] is False
    assert reserve(api, world, 10).status_code == 201


def _paid(api, world):
    created = reserve(api, world, 10)
    assert created.status_code == 201, created.text
    rid = created.json()['id']
    assert pay(api, rid).status_code == 200
    return rid


def _join(api, rid):
    return api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})


def test_reserva_ja_paga_so_entra_depois_de_aceitar(world, freeze):
    freeze(at(2, 8))
    api = login(make_user('paga655'))
    rid = _paid(api, world)
    _publish('terms', '655.2')
    assert api.get('/me').json()['active_session'] is False
    refused = _join(api, rid)
    assert refused.status_code == 403 and refused.json()['code'] == 'terms_required'
    assert api.post('/me/accept-terms', json=accept_payload(api)).status_code == 200
    assert _join(api, rid).status_code == 200


def test_sessao_em_andamento_nunca_e_derrubada(world, freeze):
    freeze(at(2, 8))
    api = login(make_user('sessao655'))
    rid = _paid(api, world)
    assert _join(api, rid).status_code == 200
    _publish('terms', '655.7')
    me = api.get('/me').json()
    assert me['terms_pending'] is True and me['active_session'] is True
    again = _join(api, rid)   # reconexão da sessão que já começou
    assert again.status_code == 200, again.text
    sid = again.json()['session_id']
    assert api.post(f'/sessions/{sid}/end').status_code == 200
    assert api.get('/me').json()['active_session'] is False


def test_pagar_e_remarcar_exigem_aceite_mas_cancelar_e_suporte_nao(world, freeze):
    freeze(at(2, 7))
    api = login(make_user('livre655'))
    unpaid = reserve(api, world, 10, mode='scheduled', start_at=at(2, 9, 30)).json()['id']
    _publish('terms', '655.8')
    refused = api.post(f'/reservations/{unpaid}/checkout', json={'method': 'pix'})
    assert refused.status_code == 403 and refused.json()['code'] == 'terms_required'
    moved = api.post(f'/reservations/{unpaid}/reschedule', json={'game_id': str(world['game']['id']),
                                                                 'console_id': str(world['console']['id'])})
    assert moved.status_code == 403 and moved.json()['code'] == 'terms_required'
    ticket = api.post('/support/tickets', json={'subject': 'Reembolso', 'category': 'pagamento', 'message': 'Quero meu valor.'})
    assert ticket.status_code == 201, ticket.text
    cancelled = api.post(f'/reservations/{unpaid}/cancel', json={'reason': 'Nao aceito os novos termos'})
    assert cancelled.status_code == 200, cancelled.text
    assert api.get('/me/deletion-eligibility').status_code == 200


def test_equipe_so_e_cobrada_ao_reservar_e_conta_excluida_nao_fica_pendente(world, freeze):
    freeze(at(2, 8))
    admin, staff = admin_api('equipe655')
    _publish('privacy', '655.3')
    assert admin.get('/admin/policies').status_code == 200
    blocked = reserve(admin, world, 10)
    assert blocked.status_code == 403 and blocked.json()['code'] == 'terms_required'
    with tx() as conn:
        conn.execute('update users set deleted_at=now() where id=%s', (staff['id'],))
        assert legal.terms_pending(conn, staff['id']) is False


@pytest.mark.parametrize('status, starts_in', [('confirmed', 29), ('confirmed', -5), ('needs_resolution', -5)])
def test_reserva_sem_sessao_iniciada_nao_conta_como_em_andamento(world, freeze, status, starts_in):
    freeze(at(2, 8))
    api = login(make_user('janela655'))
    rid = reserve(api, world, 10).json()['id']
    start = timeutil.now() + timedelta(minutes=starts_in)
    with tx() as conn:
        conn.execute('update reservations set status=%s, starts_at=%s, ends_at=%s, blocked_until=%s where id=%s',
                     (status, start, start + timedelta(minutes=10), start + timedelta(minutes=10), rid))
    _publish('terms', '655.4')
    assert api.get('/me').json()['active_session'] is False


def test_documento_que_mudou_depois_de_exibido_nao_e_aceito(world):
    user = make_user('mudou655')
    api = login(user)
    _publish('terms', '655.5')
    shown = accept_payload(api)
    _publish('terms', '655.6')
    refused = api.post('/me/accept-terms', json=shown)
    assert refused.status_code == 409 and refused.json()['code'] == 'outdated_terms'
    assert api.post('/me/accept-terms', json={**shown, 'documents': {}}).status_code == 409
    assert _rows(user['id']) == []
    sent = accept_payload(api)
    extra = {**sent, 'documents': {**sent['documents'], 'intruso': 'x' * 500}}
    assert api.post('/me/accept-terms', json=extra).status_code == 200
    with tx() as conn:
        audit = one(conn, "select details from audit_logs where action='user.terms_accepted' and actor_user_id=%s", (user['id'],))
    assert audit['details']['documents'] == sent['documents']


def test_aceite_exige_sessao_e_token_csrf(world):
    api = login(make_user('csrf655'))
    body = accept_payload(api)
    assert Api().post('/me/accept-terms', json=body).status_code == 401
    assert api.c.post('/api/me/accept-terms', json=body).status_code == 403


def test_entrada_recusada_por_aceite_nao_marca_tentativa_nem_estorna(world, freeze, agent):
    """Venda direta: a recusa por falta de aceite não é falha nossa."""
    api, rid, sid = waiting_session(world, freeze, agent)
    _publish('terms', '655.9')
    refused = api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert refused.status_code == 403 and refused.json()['code'] == 'terms_required'
    with tx() as conn:
        assert one(conn, 'select direct_join_attempt_at from reservations where id=%s', (rid,))['direct_join_attempt_at'] is None
    assert finish(sid, 'no_show') == 'no_show'
    assert refunds_of(rid) == []
