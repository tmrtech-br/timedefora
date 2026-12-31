"""Card 655 (pacote 1): conta com senha também aceita a versão vigente; só reserva nova é impedida."""
from datetime import timedelta

import pytest

from app.core.db import all_, one, tx
from app.core import timeutil
from app.services import legal
from conftest import Api, accept_payload, admin_api, at, login, make_user, reserve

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


def test_sessao_em_andamento_e_marcada_para_o_site_nao_redirecionar(world, freeze):
    freeze(at(2, 8))
    user = make_user('sessao655')
    api = login(user)
    created = reserve(api, world, 10)
    assert created.status_code == 201, created.text
    with tx() as conn:
        conn.execute("update reservations set status='active' where id=%s", (created.json()['id'],))
    _publish('terms', '655.2')
    me = api.get('/me').json()
    assert me['terms_pending'] is True and me['active_session'] is True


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


@pytest.mark.parametrize('status, starts_in, expected', [
    ('confirmed', 29, True), ('confirmed', 31, False), ('needs_resolution', -5, True), ('pending_payment', -5, False),
])
def test_janela_da_sessao_em_andamento(world, freeze, status, starts_in, expected):
    freeze(at(2, 8))
    api = login(make_user('janela655'))
    rid = reserve(api, world, 10).json()['id']
    start = timeutil.now() + timedelta(minutes=starts_in)
    with tx() as conn:
        conn.execute('update reservations set status=%s, starts_at=%s, ends_at=%s, blocked_until=%s where id=%s',
                     (status, start, start + timedelta(minutes=10), start + timedelta(minutes=10), rid))
    _publish('terms', '655.4')
    assert api.get('/me').json()['active_session'] is expected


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
