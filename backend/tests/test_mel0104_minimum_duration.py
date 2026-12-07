"""Regressão MEL-0104: piso de dez minutos nas APIs de reserva e oferta."""
import pytest

from app.core.db import tx
from conftest import admin_api, at, login, make_user, reserve

MESSAGE = 'A duração mínima é de 10 minutos.'


@pytest.mark.parametrize('mode', ['queue', 'scheduled'])
@pytest.mark.parametrize('per_minute', [False, True])
@pytest.mark.parametrize('minutes,status', [(9, 422), (10, 201)])
def test_reservation_minimum(world, mode, minutes, status, per_minute):
    if per_minute:
        with tx() as conn:
            conn.execute("insert into global_settings(key, value) values ('booking_rate_cents_per_minute', '100') "
                         "on conflict (key) do update set value='100'")
    api = login(make_user('minimo_reserva'))
    response = reserve(api, world, minutes, mode=mode, start_at=at(2, 9) if mode == 'scheduled' else None)
    assert response.status_code == status, response.text
    if status == 422:
        assert response.json()['detail'] == MESSAGE
    else:
        from datetime import datetime, timedelta
        data = response.json()
        assert datetime.fromisoformat(data['ends_at']) - datetime.fromisoformat(data['starts_at']) == timedelta(minutes=10)


@pytest.mark.parametrize('minutes,status', [(9, 422), (10, 200)])
def test_quote_minimum(world, minutes, status):
    api = login(make_user('minimo_cotacao'))
    response = api.get('/catalog/games/gta-vi/quote', params={'minutes': minutes, 'mode': 'scheduled', 'start_at': at(2, 9).isoformat()})
    assert response.status_code == status, response.text
    if minutes == 9:
        assert response.json()['detail'] == MESSAGE
    else:
        assert response.json()['available'] is True


@pytest.mark.parametrize('minutes,status', [(9, 422), (10, 201)])
def test_admin_game_and_package_minimum(world, minutes, status):
    api, _ = admin_api()
    game = api.post('/admin/games', json={'slug': 'minimo-teste', 'title': 'Mínimo teste', 'min_minutes': minutes})
    assert game.status_code == status, game.text
    package = api.post('/admin/packages', json={'name': 'Mínimo teste', 'minutes': minutes, 'price_cents': 1000})
    assert package.status_code == status, package.text
    coupon = api.post('/admin/coupons', json={'code': 'MINIMO10', 'discount_type': 'percent', 'discount_value': 10, 'min_minutes': minutes})
    assert coupon.status_code == status, coupon.text
    edited = api.patch(f"/admin/games/{world['game']['id']}", json={'min_minutes': minutes})
    assert edited.status_code == (422 if minutes == 9 else 200), edited.text
    if minutes == 9:
        assert game.json()['detail'] == package.json()['detail'] == coupon.json()['detail'] == edited.json()['detail'] == MESSAGE


@pytest.mark.parametrize('minutes,status', [(9, 422), (10, 200)])
def test_owner_console_minimum(world, minutes, status):
    user = make_user('dono_minimo', roles=('owner',))
    api = login(user)
    terms = api.get('/owner/terms').json()
    assert api.post('/owner/enrollment', json={'policy_version_id': terms['id'], 'accepted': True}).status_code == 200
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=%s where id=%s', (user['id'], world['console']['id']))
    base = f"/owner/consoles/{world['console']['id']}"
    rate = api.put(base + '/availability', json={'min_minutes': minutes, 'max_minutes': 60, 'rate_unit': 'minute', 'rate_cents': 100})
    assert rate.status_code == status, rate.text
    game = api.post(base + '/game-drafts', json={'title': 'Jogo mínimo', 'min_minutes': minutes})
    assert game.status_code == (422 if minutes == 9 else 201), game.text
    if minutes == 9:
        assert rate.json()['detail'] == game.json()['detail'] == MESSAGE
    else:
        path = base + '/game-drafts/' + game.json()['id']
        for minimum, expected in ((9, 422), (10, 200)):
            edited = api.patch(path, json={'title': 'Jogo mínimo', 'min_minutes': minimum})
            assert edited.status_code == expected, edited.text
            if minimum == 9:
                assert edited.json()['detail'] == MESSAGE


def test_legacy_offers_cannot_bypass_minimum(world):
    from app.services import scheduling
    with tx() as conn:
        conn.execute('update games set min_minutes=1 where id=%s', (world['game']['id'],))
        conn.execute("insert into price_packages(name, minutes, price_cents, active) values ('Legado', 5, 100, true)")
        game = {**world['game'], 'min_minutes': 1}
        assert all(offer['minutes'] >= 10 for offer in scheduling.offered_minutes(conn, game))
        assert scheduling.resolve_package(conn, game, world['console']['id'], None, 9, at(2, 9)) is None
    api = login(make_user('legado_minimo'))
    response = reserve(api, world, 9)
    assert response.status_code == 422 and response.json()['detail'] == MESSAGE
