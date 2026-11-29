"""Concluir um pedido de exclusão anonimiza a conta sem violar as regras do banco."""
from app.core.db import one, tx

from conftest import admin_api, login, make_user


def test_concluir_pedido_de_exclusao_anonimiza_a_conta():
    user = make_user('vai_sair')
    api = login(user)
    asked = api.post('/me/data-requests', json={'request_type': 'deletion', 'details': ''}).json()
    staff, _ = admin_api('equipe_lgpd')

    done = staff.post(f"/admin/data-requests/{asked['id']}/resolve", json={'status': 'completed', 'resolution': 'Conta excluída.'})

    assert done.status_code == 200, done.text
    with tx() as conn:
        row = one(conn, 'select username, email, full_name, status, password_hash from users where id=%s', (user['id'],))
    assert row['status'] == 'deleted' and row['password_hash'] is None and row['full_name'] == 'Usuário removido'
    assert row['username'].startswith('removido_') and row['email'].endswith('@removido.invalid')
