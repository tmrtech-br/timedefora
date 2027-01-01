"""Card 530: nenhum documento legal mostra o CPF do fornecedor nem "Ltda" junto dele."""
import re

from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from app.core.db import insert, one, tx
from app.main import app

from conftest import at, login, make_user, reserve

CPF_RE = re.compile(r'(?<!\d)\d{3}\.?\d{3}\.?\d{3}-?\d{2}(?!\d)')
CPF_FICTICIO = '529.982.247-25'


def _set_supplier():
    with tx() as conn:
        for key, value in (('company_legal_name', 'Time de Fora Ltda'), ('company_document', CPF_FICTICIO),
                           ('company_address', 'Fortaleza/CE'), ('support_email', 'suporte@timedefora.com.br')):
            conn.execute('insert into global_settings(key, value) values (%s, %s) '
                         'on conflict(key) do update set value=excluded.value', (key, Jsonb(value)))


def test_public_policy_pages_have_no_cpf_nor_ltda(world):
    _set_supplier()
    pub = TestClient(app)
    api = login(make_user('leitor_cpf667'))
    for kind in ('terms', 'privacy', 'cancellation', 'owner_terms'):
        # Card 667: o termo do proprietário não tem rota pública; vem da rota logada de adesão.
        res = api.get('/owner/program-terms') if kind == 'owner_terms' else pub.get(f'/policies/{kind}')
        assert res.status_code == 200, res.text
        body = res.json()['body']
        assert not CPF_RE.search(body), kind
        assert 'CPF ' + CPF_FICTICIO not in body
        assert 'Time de Fora Ltda' not in body, kind
        if kind != 'owner_terms':
            assert 'Time de Fora, com endereço em Fortaleza/CE' in body, kind
            assert '@timedefora.com.br' in body


def test_frozen_acceptance_is_shown_without_cpf(world, freeze):
    freeze(at(2, 9, 0))
    _set_supplier()
    user = make_user()
    api = login(user)
    booking = reserve(api, world, 30)
    assert booking.status_code == 201, booking.text
    rid = booking.json()['id']
    frozen = f'Plataforma operada por Time de Fora Ltda, inscrito no CPF {CPF_FICTICIO}, com endereço em Fortaleza/CE.'
    with tx() as conn:
        doc = one(conn, "select id from policy_documents where kind='cancellation' and is_current")
        conn.execute('delete from policy_acceptances where reservation_id=%s', (rid,))
        insert(conn, 'policy_acceptances', {'user_id': user['id'], 'reservation_id': rid, 'policy_id': doc['id'],
                                            'context': 'checkout', 'details': Jsonb({'body': frozen})})

    shown = api.get(f'/reservations/{rid}').json()['cancellation_policy']['body']

    assert shown == 'Plataforma operada por Time de Fora, com endereço em Fortaleza/CE.'
    with tx() as conn:  # o registro do aceite continua intacto
        stored = one(conn, 'select details from policy_acceptances where reservation_id=%s', (rid,))
    assert stored['details']['body'] == frozen
