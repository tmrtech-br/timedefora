"""Card 503 (A2): operador comum não recebe dinheiro da prévia de manutenção, dos incidentes nem dos preços dos
proprietários; administrador continua recebendo."""
from app.core.db import insert, tx
from conftest import admin_api, at, login, make_user, pay, reserve


def _equipe():
    operator, _ = admin_api(username='operador_a2', role='operator')
    boss, _ = admin_api(username='admin_a2', role='admin')
    return operator, boss


def test_previa_de_manutencao(world, freeze):
    freeze(at(2, 8))
    player = login(make_user('jogador_a2'))
    assert pay(player, reserve(player, world, 10, 'scheduled', at(2, 9)).json()['id']).status_code == 200
    operator, boss = _equipe()
    path = f"/admin/consoles/{world['console']['id']}/maintenance-preview"
    hidden, visible = operator.get(path).json(), boss.get(path).json()
    assert len(hidden) == len(visible) == 1
    assert 'refund_cents' not in hidden[0] and hidden[0]['code'] == visible[0]['code']
    assert visible[0]['refund_cents'] > 0


def test_incidentes(world):
    with tx() as conn:
        insert(conn, 'service_incidents', {'console_id': world['console']['id'], 'kind': 'other', 'description': 'Teste A2',
                                           'owner_approved_cents': 700})
    operator, boss = _equipe()
    hidden, visible = operator.get('/admin/incidents').json(), boss.get('/admin/incidents').json()
    assert hidden and all('owner_approved_cents' not in row for row in hidden)
    assert [row['owner_approved_cents'] for row in visible] == [700]


def test_precos_dos_proprietarios(world):
    owner = make_user('dono_a2', roles=('client', 'owner'))
    cid = world['console']['id']
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=%s where id=%s', (owner['id'], cid))
        insert(conn, 'owner_console_rates', {'console_id': cid, 'rate_unit': 'minute', 'rate_cents': 123,
                                             'min_minutes': 10, 'max_minutes': 60})
    operator, boss = _equipe()
    hidden = operator.get('/admin/packages/owner-rates').json()
    visible = boss.get('/admin/packages/owner-rates').json()
    assert 'per_minute_cents' not in hidden and isinstance(hidden['general_active'], bool)
    assert hidden['rates'] and all('rate_cents' not in r and 'rate_unit' not in r for r in hidden['rates'])
    assert visible['rates'][0]['rate_cents'] == 123 and isinstance(visible['per_minute_cents'], int)


def test_reserva_de_outra_pessoa(world, freeze):
    freeze(at(2, 8))
    player = login(make_user('jogador_a2_reserva'))
    rid = reserve(player, world, 10, 'scheduled', at(2, 9)).json()['id']
    operator, boss = _equipe()
    path, money = f'/reservations/{rid}', ('total_cents', 'price_cents', 'discount_cents')
    hidden, visible, own = operator.get(path), boss.get(path), player.get(path)
    assert hidden.status_code == visible.status_code == own.status_code == 200, hidden.text
    assert not [f for f in money if f in hidden.json()] and hidden.json()['id'] == rid
    assert all(f in visible.json() for f in money) and all(f in own.json() for f in money)
