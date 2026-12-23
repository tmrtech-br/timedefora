"""Card 504: enviar o reconhecimento para aprovação exige a chave Pix e pelo menos um jogo reconhecido."""
import pytest

from app.core import timeutil
from app.core.db import insert, one, tx
from conftest import add_pix, at
from test_owner import _approved_owner_console, _staff_apply_connection


def _tested_console(world, freeze, username):
    api, admin, user, cid, agent, account = _approved_owner_console(world, freeze, username)
    assert _staff_apply_connection(admin, cid, {
        'method': 'remote_play_native', 'network_route': 'internet_psn', 'agent_id': agent,
        'psn_account_id': account, 'console_identifier': 'PS4-TESTE', 'resolution': '720p', 'fps': 30,
    }).status_code == 200
    now = timeutil.now()
    with tx() as conn:
        conn.execute('''update console_connection_configs set connection_status='online', video_validated_at=%s,
                        audio_validated_at=%s, control_validated_at=%s, heartbeat_validated_at=%s, validated_at=%s
                        where console_id=%s''', (now, now, now, now, now, cid))
    return api, admin, user, cid


@pytest.mark.parametrize('destination', [None, 'bank'])
def test_envio_do_reconhecimento_exige_chave_pix(world, freeze, destination):
    api, admin, user, cid = _tested_console(world, freeze, 'sem_pix')
    gid = str(world['game']['id'])
    with tx() as conn:
        conn.execute('delete from owner_payout_destinations where user_id=%s', (user['id'],))
        if destination:
            add_pix(conn, user['id'], kind=destination)
    assert api.put(f'/owner/consoles/{cid}/launch-scripts/{gid}/title',
                   json={'title_id': 'CUSA05904', 'title_name': 'Jogo', 'from_detection': True}).status_code == 200
    submit = f'/owner/consoles/{cid}/launch-scripts/submit'

    refused = api.post(submit)
    assert refused.status_code == 409 and refused.json()['code'] == 'pix_required', refused.text
    assert admin.get('/admin/owner-reviews/detections').json() == []

    with tx() as conn:
        add_pix(conn, user['id'])
    accepted = api.post(submit)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()['submitted'] == 1


def test_um_jogo_reconhecido_basta_e_so_ele_e_enviado(world, freeze):
    api, admin, _, cid = _tested_console(world, freeze, 'um_de_dois')
    gid = str(world['game']['id'])
    submit = f'/owner/consoles/{cid}/launch-scripts/submit'
    with tx() as conn:
        other = insert(conn, 'games', {**{k: v for k, v in one(conn, 'select * from games where id=%s', (gid,)).items()
                                          if k in ('description', 'status', 'min_minutes', 'max_minutes')},
                                       'title': 'Jogo sem reconhecimento', 'slug': 'jogo-sem-reconhecimento'})
        first = one(conn, 'select * from console_game_assignments where console_id=%s and game_id=%s', (cid, gid))
        insert(conn, 'console_game_assignments', {'console_id': cid, 'game_id': other['id'], 'status': first['status'],
                                                  'starts_at': at(4, 8), 'ends_at': at(4, 12)})

    refused = api.post(submit)   # nenhum reconhecido
    assert refused.status_code == 409 and refused.json()['code'] == 'game_not_detected', refused.text
    assert admin.get('/admin/owner-reviews/detections').json() == []

    assert api.put(f'/owner/consoles/{cid}/launch-scripts/{gid}/title',
                   json={'title_id': 'CUSA05904', 'title_name': 'Jogo', 'from_detection': True}).status_code == 200
    accepted = api.post(submit)   # um reconhecido e um não
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()['submitted'] == 1
    games = admin.get('/admin/owner-reviews/detections').json()[0]['games']
    assert [g['game_id'] for g in games] == [gid]

    # Publicar também pede um só: o jogo sem reconhecimento fica oculto, sem bloquear.
    assert admin.post(f'/admin/consoles/{cid}/launch-scripts/{gid}/review', json={'approve': True}).status_code == 200
    assert api.get(f'/owner/consoles/{cid}/review').json()['publication_games']['offered_count'] == 1
    published = api.post(f'/owner/consoles/{cid}/publish')
    assert published.status_code == 200 and published.json()['is_published'] is True, published.text
