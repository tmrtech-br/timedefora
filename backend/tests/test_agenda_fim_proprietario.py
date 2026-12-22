"""Console de proprietário: o fim da janela é dele; a equipe não encurta nem estende."""
from app.core.db import one, tx

from conftest import admin_api, at, make_user


def _give_owner(world):
    owner = make_user('dono_agenda', roles=('client', 'owner'))
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=%s where id=%s', (owner['id'], world['console']['id']))


def _ends_at(world):
    with tx() as conn:
        return one(conn, 'select ends_at from console_game_assignments where id=%s', (world['assignment']['id'],))['ends_at']


def test_equipe_nao_estende_nem_encurta_o_fim_de_console_de_proprietario(world):
    _give_owner(world)
    api, _ = admin_api()
    path = f"/admin/assignments/{world['assignment']['id']}"
    for new_end in (at(2, 11), at(2, 9)):
        for extra in ({}, {'resolution': 'cancel_and_refund'}):
            res = api.patch(path, json={'ends_at': new_end.isoformat(), 'reason': 'Ajuste da equipe', **extra})
            assert res.status_code == 403, res.text
            assert res.json()['code'] == 'owner_window_end'
    assert _ends_at(world) == at(2, 10)
    res = api.put(f"/admin/consoles/{world['console']['id']}/hours",
                  json={'hours': [], 'starts_at': at(2, 8).isoformat(), 'ends_at': at(2, 9).isoformat()})
    assert res.status_code == 403, res.text
    # reenviar o mesmo fim não é alteração
    res = api.patch(path, json={'ends_at': at(2, 10).isoformat(), 'notes': 'ok', 'reason': 'Anotação'})
    assert res.status_code == 200, res.text
    rows = api.get('/admin/assignments').json()
    assert [r['owner_console'] for r in rows] == [True]


def test_console_da_plataforma_continua_com_fim_editavel(world):
    api, _ = admin_api()
    res = api.patch(f"/admin/assignments/{world['assignment']['id']}",
                    json={'ends_at': at(2, 11).isoformat(), 'reason': 'Ajuste da equipe'})
    assert res.status_code == 200, res.text
    assert _ends_at(world) == at(2, 11)
    assert [r['owner_console'] for r in api.get('/admin/assignments').json()] == [False]
