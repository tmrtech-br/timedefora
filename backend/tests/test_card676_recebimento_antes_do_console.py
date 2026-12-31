"""Card 676: console novo do proprietário só com o recebimento configurado."""
from app.config import settings
from app.core.db import tx
from app.services import stripe_accounts
from conftest import add_pix, make_user
from test_card597_cadastro import connect, use_stripe  # noqa: F401  (fixture)
from test_owner import _owner

NEW = {'code': 'PS5-676', 'name': 'Console 676', 'platform_code': 'PS5'}


def _sql(query, *args):
    with tx() as conn:
        conn.execute(query, args)


def _pix(user, kind='pix'):
    with tx() as conn:
        add_pix(conn, user['id'], kind)


def _refused(api, *missing):
    response = api.post('/owner/consoles', json=NEW)
    assert response.status_code == 409, response.text
    assert response.json()['code'] == 'payout_setup_required'
    detail = response.json()['detail']
    assert 'configure seu recebimento' in detail
    assert ('Pix: falta' in detail) == ('pix' in missing) and ('Stripe:' in detail) == ('stripe' in missing)
    assert api.get('/owner/consoles').json() == []


def test_sem_stripe_habilitado_exige_somente_pix(world):
    api, user = _owner('dono_676')
    _refused(api, 'pix')
    _pix(user, 'bank')   # conta bancária legada não conta
    _refused(api, 'pix')
    _pix(user)
    assert api.post('/owner/consoles', json=NEW).status_code == 201


def test_com_stripe_habilitado_exige_pix_e_conta_ativa(world, connect, monkeypatch):
    api, user = _owner('dono_676s')
    use_stripe(user, monkeypatch=monkeypatch)
    # Sem console nenhum, o proprietário da lista de teste já vê o cadastro no Stripe.
    assert api.get('/me/stripe-account').json()['enabled'] is True
    _refused(api, 'pix', 'stripe')
    _pix(user)
    _refused(api, 'stripe')
    _sql("insert into stripe_accounts(user_id, status) values (%s, 'restricted')", user['id'])
    _refused(api, 'stripe')
    _sql("update stripe_accounts set status='active' where user_id=%s", user['id'])
    assert api.post('/owner/consoles', json=NEW).status_code == 201


def test_fora_da_lista_de_teste_stripe_nao_e_exigido(world, connect, monkeypatch):
    api, user = _owner('dono_676f')
    use_stripe(user, monkeypatch=monkeypatch)
    monkeypatch.setattr(settings, 'stripe_test_user_ids', ())
    _pix(user)
    assert api.post('/owner/consoles', json=NEW).status_code == 201


def test_recebedor_exige_papel_de_proprietario_vigente(world):
    user = make_user('dono_676p', roles=('client', 'owner'))
    with tx() as conn:
        assert stripe_accounts.is_payee(conn, user['id'])
    _sql('update role_assignments set revoked_at=now() where user_id=%s', user['id'])
    with tx() as conn:
        assert not stripe_accounts.is_payee(conn, user['id'])
