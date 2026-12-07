"""A exclusão exige prova do titular; o administrador não pode substituí-la."""
from uuid import uuid4

from app.core.db import one, tx
from app.services.account_deletion import process_cleanup

from conftest import admin_api, login, make_user


def test_concluir_pedido_de_exclusao_anonimiza_a_conta():
    user = make_user('vai_sair')
    api = login(user)
    asked = api.post('/me/data-requests', json={'request_type': 'deletion', 'details': '',
        'current_password': user['password'], 'confirmed': True, 'idempotency_key': str(uuid4())})
    assert asked.status_code == 202, asked.text
    protocol = asked.json()['protocol']
    assert api.get('/me').status_code == 401
    process_cleanup()
    staff, _ = admin_api('equipe_lgpd')

    done = staff.post(f"/admin/data-requests/{protocol}/resolve", json={'status': 'completed', 'resolution': 'Conta excluída.'})

    assert done.status_code == 200, done.text
    with tx() as conn:
        row = one(conn, 'select username, email, full_name, status, password_hash from users where id=%s', (user['id'],))
    assert row['status'] == 'deleted' and row['password_hash'] is None and row['full_name'] == 'Usuário removido'
    assert row['username'].startswith('removido_') and row['email'].endswith('@removido.invalid')
    with tx() as conn:
        assert one(conn, 'select status from data_subject_requests where id=%s', (protocol,))['status'] == 'excluido'


def test_administrador_nao_pode_concluir_pedido_legado_sem_prova_do_titular():
    user = make_user('pedido_legado')
    with tx() as conn:
        d = conn.execute("insert into data_subject_requests(user_id,request_type) values (%s,'deletion') returning id", (user['id'],)).fetchone()
    staff, _ = admin_api('equipe_lgpd')
    done = staff.post(f"/admin/data-requests/{d['id']}/resolve", json={'status': 'completed', 'resolution': 'Conta excluída.'})
    assert done.status_code == 409 and done.json()['code'] == 'deletion_requires_subject'
    with tx() as conn:
        row = one(conn, 'select status,password_hash,email from users where id=%s', (user['id'],))
    assert row['status'] == 'active' and row['password_hash'] and row['email'] == user['email']
