"""Testes da cotação pública do próximo horário disponível (/catalog/games/{slug}/quote)."""
from datetime import datetime

from app.core.db import get_pool, tx
from conftest import Api, at, login, make_user, reserve


def test_quote_next_slot_available(world):
    r = Api().get('/catalog/games/gta-vi/quote', params={'minutes': 30, 'mode': 'queue'})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data['available'] is True
    assert data['console_name'] == 'PS5 nº 01'
    assert data['timezone'] == 'America/Fortaleza'
    assert datetime.fromisoformat(data['starts_at']) == at(2, 8, 0)
    assert datetime.fromisoformat(data['ends_at']) == at(2, 8, 30)
    assert not ({'user_id', 'username', 'email'} & data.keys())
    with get_pool().connection() as c:
        assert c.execute('select count(*) n from reservations').fetchone()['n'] == 0


def test_quote_existing_reservation_pushes_next_slot(world):
    u1 = make_user('jogador1')
    api1 = login(u1)
    r1 = reserve(api1, world, 30, mode='scheduled', start_at=at(2, 8, 0))
    assert r1.status_code == 200, r1.text

    r = Api().get('/catalog/games/gta-vi/quote', params={'minutes': 30, 'mode': 'queue'})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data['available'] is True
    assert datetime.fromisoformat(data['starts_at']) == at(2, 8, 30)
    assert datetime.fromisoformat(data['ends_at']) == at(2, 9, 0)


def test_quote_without_eligible_console(world):
    with tx() as conn:
        conn.execute("update consoles set status='offline' where id=%s", (world['console']['id'],))

    r = Api().get('/catalog/games/gta-vi/quote', params={'minutes': 30, 'mode': 'queue'})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data['available'] is False
    assert 'starts_at' not in data
    assert data['timezone'] == 'America/Fortaleza'
    assert 'Nenhum console' in data['message']


def test_quote_different_duration_changes_next_slot(world):
    u1 = make_user('jogador1')
    api1 = login(u1)
    r1 = reserve(api1, world, 10, mode='scheduled', start_at=at(2, 8, 15))
    assert r1.status_code == 200, r1.text

    q10 = Api().get('/catalog/games/gta-vi/quote', params={'minutes': 10, 'mode': 'queue'})
    q30 = Api().get('/catalog/games/gta-vi/quote', params={'minutes': 30, 'mode': 'queue'})
    assert q10.status_code == 200 and q30.status_code == 200
    d10, d30 = q10.json(), q30.json()
    assert d10['available'] is True and d30['available'] is True
    assert datetime.fromisoformat(d10['starts_at']) == at(2, 8, 0)
    assert datetime.fromisoformat(d30['starts_at']) == at(2, 8, 25)
    assert datetime.fromisoformat(d30['ends_at']) == at(2, 8, 55)
