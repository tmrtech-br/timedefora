"""Card 518: o proprietário não tira o console do ar com sessão ou reserva ativa (decisão do dono)."""
from datetime import timedelta
from uuid import uuid4

import pytest

from app.core import timeutil
from app.core.db import insert, one, tx
from conftest import make_user
from test_card504_pix_reconhecimento import _tested_console


def _publicado(world, freeze, name):
    api, _, owner, cid = _tested_console(world, freeze, name)
    with tx() as conn:
        conn.execute('update consoles set is_published=true where id=%s', (cid,))
    return api, owner, cid


def _reserva(world, owner, cid, *, inicio, status='confirmed', minutos=30):
    """`inicio` em minutos a partir de agora (negativo = já começou)."""
    player = make_user('jog_' + uuid4().hex[:8])
    start = timeutil.now() + timedelta(minutes=inicio)
    end = start + timedelta(minutes=minutos)
    with tx() as conn:
        assignment = one(conn, 'select id from console_game_assignments where console_id=%s and game_id=%s',
                         (cid, world['game']['id']))
        return insert(conn, 'reservations', {
            'code': 'R' + uuid4().hex[:8].upper(), 'user_id': player['id'], 'game_id': world['game']['id'],
            'console_id': cid, 'assignment_id': assignment['id'], 'mode': 'scheduled', 'minutes': minutos,
            'starts_at': start, 'ends_at': end, 'blocked_until': end, 'status': status, 'price_cents': 100,
            'total_cents': 100, 'owner_user_id': owner['id'], 'owner_share_bps': 5000})


def _publicacao(cid):
    with tx() as conn:
        return one(conn, 'select is_published from consoles where id=%s', (cid,))['is_published']


def _recusado(api, cid):
    assert api.get(f'/owner/consoles/{cid}/review').json()['in_use'] is True
    r = api.post(f'/owner/consoles/{cid}/unpublish')
    assert r.status_code == 409 and r.json()['code'] == 'console_in_use', r.text
    assert r.json()['detail'] == 'Há sessão ou reserva ativa neste console. Espere terminar para tirar do ar.'
    assert _publicacao(cid) is True


def _liberado(api, cid):
    assert api.get(f'/owner/consoles/{cid}/review').json()['in_use'] is False
    r = api.post(f'/owner/consoles/{cid}/unpublish')
    assert r.status_code == 200, r.text
    assert _publicacao(cid) is False


@pytest.mark.parametrize('inicio,status', [(-10, 'confirmed'), (-10, 'active'), (45, 'confirmed'), (60, 'confirmed')])
def test_reserva_em_curso_ou_proxima_impede(world, freeze, inicio, status):
    api, owner, cid = _publicado(world, freeze, 'dono_518_bloqueia')
    _reserva(world, owner, cid, inicio=inicio, status=status)
    _recusado(api, cid)


@pytest.mark.parametrize('inicio,status', [(61, 'confirmed'), (-120, 'confirmed'), (10, 'cancelled'), (-10, 'completed'),
                                           (-10, 'expired'), (10, 'refunded')])
def test_reserva_distante_encerrada_ou_cancelada_nao_impede(world, freeze, inicio, status):
    api, owner, cid = _publicado(world, freeze, 'dono_518_libera')
    _reserva(world, owner, cid, inicio=inicio, status=status)
    _liberado(api, cid)


def test_preparo_em_aberto_impede_mesmo_longe_do_inicio(world, freeze):
    api, owner, cid = _publicado(world, freeze, 'dono_518_preparo')
    r = _reserva(world, owner, cid, inicio=180)
    with tx() as conn:
        insert(conn, 'console_preparations', {'reservation_id': r['id'], 'console_id': cid, 'status': 'pending'})
    _recusado(api, cid)


def test_sessao_em_andamento_impede(world, freeze):
    api, owner, cid = _publicado(world, freeze, 'dono_518_sessao')
    r = _reserva(world, owner, cid, inicio=-60, status='completed')
    with tx() as conn:
        insert(conn, 'game_sessions', {'reservation_id': r['id'], 'console_id': cid, 'user_id': r['user_id'],
                                       'status': 'active', 'adapter_method': 'simulated',
                                       'contract_starts_at': r['starts_at'], 'contract_ends_at': r['ends_at']})
    _recusado(api, cid)
