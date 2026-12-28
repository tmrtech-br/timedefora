"""Card 588: detalhe do jogo sem cópia faz menos consultas e devolve exatamente a mesma resposta."""
import psycopg
import pytest

from app.core.db import insert, tx
from app.routers import catalog as routes
from app.services import catalog, scheduling
from conftest import Api, at, login, make_user

DETAIL = '/catalog/games/gta-vi'


def _more_consoles(world, total):
    with tx() as conn:
        now = conn.execute('select now() n').fetchone()['n']
        for i in range(total):
            console = insert(conn, 'consoles', {'code': f'PS5-9{i}', 'name': f'Extra {i}', 'platform_id': world['platform']['id'],
                                                'status': 'online', 'agent_id': world['agent']['id']})
            insert(conn, 'console_connection_configs', {'console_id': console['id'], 'method': 'simulated',
                                                        'agent_id': world['agent']['id'], 'connection_status': 'online',
                                                        'validated_at': now, 'video_validated_at': now,
                                                        'audio_validated_at': now, 'control_validated_at': now,
                                                        'heartbeat_validated_at': now})
            conn.execute('update consoles set is_published=true where id=%s', (console['id'],))
            insert(conn, 'console_game_assignments', {'console_id': console['id'], 'game_id': world['game']['id'],
                                                      'starts_at': at(2, 8), 'ends_at': at(2, 20)})


def _cold(client, monkeypatch, *, warm=False):
    """Resposta e número de consultas; `warm=False` esvazia os caches do processo antes."""
    if not warm:
        catalog.clear_card_cache()
        scheduling.clear_availability_cache()
    count = [0]
    original = psycopg.Cursor.execute

    def execute(self, *a, **kw):
        count[0] += 1
        return original(self, *a, **kw)

    with monkeypatch.context() as m:
        m.setattr(psycopg.Cursor, 'execute', execute)
        response = client.get(DETAIL)
    assert response.status_code == 200, response.text
    data = response.json()
    data['availability'].pop('server_time')
    return data, count[0]


@pytest.mark.parametrize('extra, saved', [(0, 3), (3, 20)])
@pytest.mark.parametrize('logged', [False, True])
def test_detalhe_frio_igual_e_com_menos_consultas(world, monkeypatch, logged, extra, saved):
    _more_consoles(world, extra)
    client = login(make_user('detalhe588')) if logged else Api()
    with monkeypatch.context() as m:
        m.setattr(routes, 'LiveBatch', lambda *a: None)      # caminho antigo, jogo a jogo
        old, old_count = _cold(client, monkeypatch)
        _, old_warm = _cold(client, monkeypatch, warm=True)
    new, new_count = _cold(client, monkeypatch)
    _, new_warm = _cold(client, monkeypatch, warm=True)
    print(f'MED logado={logged} consoles={extra + 1} frio {old_count}->{new_count} quente {old_warm}->{new_warm}')
    assert new == old
    assert new_warm <= old_warm
    assert old['availability']['consoles'] and old['packages']
    assert new_count <= old_count - saved, (old_count, new_count)
