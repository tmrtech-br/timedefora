"""Card 511 (QA 23/12): console excluído e recadastrado; o jogo do próprio dono não pode sumir nem travar o cadastro."""
import pyotp

from app.core import timeutil
from app.core.db import all_, insert, one, tx
from conftest import at
from test_psapp_inventory import inventory_world, owner_draft_world  # noqa: F401
from test_psapp_link_data import link_world  # noqa: F401


def _jogo_de_console_excluido(w, user, *, title='Rainbow Six', code='PPSA77777', creator=None, owner=None):
    """Jogo sugerido num console que o dono depois excluiu: o código ficou só no roteiro daquele console."""
    with tx() as conn:
        platform = one(conn, 'select platform_id from consoles where id=%s', (w['console']['id'],))['platform_id']
        game = insert(conn, 'games', {'title': title, 'slug': 'card511-' + code.lower(), 'status': 'published',
                                      'created_by': creator or user['id']})
        conn.execute('insert into game_platforms(game_id, platform_id) values (%s,%s)', (game['id'], platform))
        old = insert(conn, 'consoles', {'code': 'OLD-' + code, 'name': 'Antigo', 'platform_id': platform,
                                        'owner_user_id': owner or user['id'], 'deleted_at': timeutil.now()})
        insert(conn, 'console_game_assignments', {'console_id': old['id'], 'game_id': game['id'], 'status': 'archived',
                                                  'starts_at': at(4, 8), 'ends_at': at(4, 12)})
        if code:
            insert(conn, 'game_launch_scripts', {'console_id': old['id'], 'game_id': game['id'], 'title_id': code})
    return str(game['id'])


def _mfa(api, w, user):
    """A lista de jogos instalados pede dois fatores e a conta PSN do próprio proprietário."""
    with tx() as conn:
        conn.execute('set local session_replication_role = replica')
        conn.execute('update psn_accounts set owner_user_id=%s where id=%s', (user['id'], w['account']['id']))
    secret = api.post('/me/mfa/setup').json()['secret']
    assert api.post('/me/mfa/confirm', json={'code': pyotp.TOTP(secret).at(timeutil.now())}).status_code == 200


def _lista(api, w):
    r = api.get(f"/owner/consoles/{w['console']['id']}/games")
    assert r.status_code == 200, r.text
    return r.json()


def test_jogo_do_dono_reaparece_no_console_novo(owner_draft_world):
    w, api, user = owner_draft_world
    _mfa(api, w, user)
    gid = _jogo_de_console_excluido(w, user)
    data = _lista(api, w)
    assert 'PPSA77777' not in [p['code'] for p in data['inventory']['pending']]       # não é "sem cadastro"
    assert gid in [g['id'] for g in data['inventory']['games']]                        # aparece no campo "Jogo"
    assert next(g for g in data['owned_games'] if g['id'] == gid)['only_deleted_console']   # fora de "Meus jogos"
    with tx() as conn:                                                                 # nenhum vínculo sozinho
        assert not all_(conn, 'select 1 from game_launch_scripts where console_id=%s and game_id=%s', (w['console']['id'], gid))
    r = api.post(f"/owner/consoles/{w['console']['id']}/games",
                 json={'game_id': gid, 'starts_at': at(5, 8).isoformat(), 'ends_at': at(5, 12).isoformat()})
    assert r.status_code == 201, r.text
    assert not next(g for g in _lista(api, w)['owned_games'] if g['id'] == gid)['only_deleted_console']


def test_sugerir_titulo_que_ja_e_do_dono_reaproveita_o_jogo(owner_draft_world):
    w, api, user = owner_draft_world
    _mfa(api, w, user)
    gid = _jogo_de_console_excluido(w, user, code='')     # sem código guardado: o jogo continua "sem cadastro"
    path = f"/owner/consoles/{w['console']['id']}/game-drafts"
    r = api.post(path, json={'title': 'rainbow six', 'installed_code': 'PPSA77777'})
    assert r.status_code == 201, r.text
    assert r.json()['id'] == gid
    with tx() as conn:
        assert one(conn, 'select count(*) n from games where created_by=%s', (user['id'],))['n'] == 1
        row = one(conn, 'select title_id, detection_approved_at from game_launch_scripts where console_id=%s and game_id=%s',
                  (w['console']['id'], gid))
    assert row == {'title_id': 'PPSA77777', 'detection_approved_at': None}             # exige reconhecer e aprovar de novo
    data = _lista(api, w)
    assert gid in [g['id'] for g in data['inventory']['games']]
    assert not next(g for g in data['owned_games'] if g['id'] == gid)['only_deleted_console']   # cadastrado de novo
    # Sem código instalado, título repetido continua recusado.
    assert api.post(path, json={'title': 'Rainbow Six'}).json()['code'] == 'game_exists'


def test_jogo_de_outro_dono_nao_vaza_pelo_console_excluido(owner_draft_world):
    from test_owner import _owner
    w, api, user = owner_draft_world
    _, other = _owner('card511_outro_dono')
    _mfa(api, w, user)
    gid = _jogo_de_console_excluido(w, user, creator=other['id'], owner=other['id'])
    data = _lista(api, w)
    assert 'PPSA77777' in [p['code'] for p in data['inventory']['pending']]
    assert gid not in [g['id'] for g in data['inventory']['games']]


def test_historico_nao_torna_ambiguo_um_codigo_ja_mapeado(owner_draft_world):
    w, api, user = owner_draft_world
    _mfa(api, w, user)
    gid = _jogo_de_console_excluido(w, user, title='Antigo mesmo código', code='PPSA12345')
    data = _lista(api, w)
    ids = [g['id'] for g in data['inventory']['games']]
    assert str(w['game']['id']) in ids and gid not in ids
    assert 'PPSA12345' not in [p['code'] for p in data['inventory']['pending']]
