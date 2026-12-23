"""Card 504: enviar o reconhecimento para aprovação exige a chave Pix e jogo reconhecido."""
import pytest

from app.core import timeutil
from app.core.db import tx
from conftest import add_pix
from test_owner import _approved_owner_console, _staff_apply_connection


@pytest.mark.parametrize('destination', [None, 'bank'])
def test_envio_do_reconhecimento_exige_chave_pix(world, freeze, destination):
    api, admin, user, cid, agent, account = _approved_owner_console(world, freeze, 'sem_pix')
    gid = str(world['game']['id'])
    assert _staff_apply_connection(admin, cid, {
        'method': 'remote_play_native', 'network_route': 'internet_psn', 'agent_id': agent,
        'psn_account_id': account, 'console_identifier': 'PS4-TESTE', 'resolution': '720p', 'fps': 30,
    }).status_code == 200
    now = timeutil.now()
    with tx() as conn:
        conn.execute('''update console_connection_configs set connection_status='online', video_validated_at=%s,
                        audio_validated_at=%s, control_validated_at=%s, heartbeat_validated_at=%s, validated_at=%s
                        where console_id=%s''', (now, now, now, now, now, cid))
        conn.execute('delete from owner_payout_destinations where user_id=%s', (user['id'],))
        if destination:
            add_pix(conn, user['id'], kind=destination)
    assert api.put(f'/owner/consoles/{cid}/launch-scripts/{gid}/title',
                   json={'title_id': 'CUSA05904', 'title_name': 'Jogo'}).status_code == 200
    submit = f'/owner/consoles/{cid}/launch-scripts/submit'

    refused = api.post(submit)
    assert refused.status_code == 409 and refused.json()['code'] == 'pix_required', refused.text
    assert admin.get('/admin/owner-reviews/detections').json() == []

    with tx() as conn:
        add_pix(conn, user['id'])
    accepted = api.post(submit)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()['submitted'] == 1
