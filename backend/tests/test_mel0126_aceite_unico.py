"""MEL-0126: a política de cancelamento é pedida uma vez; cada reserva continua com seu registro."""
from conftest import at, login, make_user, reserve
from app.core.db import all_, tx


def accepted(api, slug):
    return api.get(f'/catalog/games/{slug}').json()['cancellation_accepted']


def rows(rid):
    with tx() as conn:
        return all_(conn, "select 1 from policy_acceptances where reservation_id=%s and context='checkout'", (rid,))


def new_version():
    with tx() as conn:
        conn.execute("update policy_documents set is_current=false where kind='cancellation' and is_current")
        conn.execute("""insert into policy_documents(kind, version, title, body, is_current)
                        values ('cancellation', 'MEL-0126-teste', 'Política', 'Texto novo', true)""")


def test_pede_uma_vez_e_de_novo_quando_a_versao_muda(world, freeze):
    freeze(at(2, 8))
    api = login(make_user())
    slug = world['game']['slug']
    assert accepted(api, slug) is False
    rid = reserve(api, world, 10).json()['id']
    assert len(rows(rid)) == 1
    assert api.get(f'/reservations/{rid}').json()['refund_min_minutes'] > 0
    assert accepted(api, slug) is True
    new_version()
    assert accepted(api, slug) is False
