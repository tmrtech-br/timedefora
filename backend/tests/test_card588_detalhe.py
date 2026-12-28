"""Card 588: detalhe do jogo sem cópia faz menos consultas e devolve exatamente a mesma resposta."""
import psycopg
import pytest

from app.core.db import insert, tx
from app.services import catalog, scheduling
from app.services.catalog_batch import LiveBatch
from conftest import Api, at, login, make_user, pay, reserve

DETAIL = '/catalog/games/gta-vi'


def _more_consoles(world, total, *, game_id=None, prefix='9'):
    with tx() as conn:
        now = conn.execute('select now() n').fetchone()['n']
        for i in range(total):
            console = insert(conn, 'consoles', {'code': f'PS5-{prefix}{i}', 'name': f'Extra {prefix}{i}', 'platform_id': world['platform']['id'],
                                                'status': 'online', 'agent_id': world['agent']['id']})
            insert(conn, 'console_connection_configs', {'console_id': console['id'], 'method': 'simulated',
                                                        'agent_id': world['agent']['id'], 'connection_status': 'online',
                                                        'validated_at': now, 'video_validated_at': now,
                                                        'audio_validated_at': now, 'control_validated_at': now,
                                                        'heartbeat_validated_at': now})
            conn.execute('update consoles set is_published=true where id=%s', (console['id'],))
            insert(conn, 'console_game_assignments', {'console_id': console['id'], 'game_id': game_id or world['game']['id'],
                                                      'starts_at': at(2, 8), 'ends_at': at(2, 20)})


def _old_path(m):
    """Caminho anterior ao card 588: card e ofertas jogo a jogo, sem a leitura em lote."""
    card = catalog.card
    m.setattr(catalog, 'card', lambda *a, **kw: card(*a, **{**kw, 'batch': None}))
    m.setattr(LiveBatch, 'used', False)


def _cold(client, monkeypatch, *, warm=False, url=DETAIL):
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
        response = client.get(url)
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
        _old_path(m)
        old, old_count = _cold(client, monkeypatch)
        _, old_warm = _cold(client, monkeypatch, warm=True)
    new, new_count = _cold(client, monkeypatch)
    _, new_warm = _cold(client, monkeypatch, warm=True)
    print(f'MED logado={logged} consoles={extra + 1} frio {old_count}->{new_count} quente {old_warm}->{new_warm}')
    assert new == old
    assert new_warm <= old_warm
    assert old['availability']['consoles'] and old['packages']
    assert new_count <= old_count - saved, (old_count, new_count)


def _other_game(world):
    with tx() as conn:
        game = insert(conn, 'games', {'slug': 'outro-jogo', 'title': 'Outro jogo', 'status': 'published', 'is_demo': True,
                                      'min_minutes': 10, 'max_minutes': 120})
        insert(conn, 'game_platforms', {'game_id': game['id'], 'platform_id': world['platform']['id']})
    return game['id']


@pytest.mark.parametrize('psapp', [False, True])
def test_consoles_de_outros_jogos_nao_pesam_no_detalhe(world, monkeypatch, psapp):
    with tx() as conn:
        conn.execute("insert into global_settings(key, value) values ('psapp_link_enabled', %s) "
                     'on conflict (key) do update set value=excluded.value', ('true' if psapp else 'false',))
    client = Api()
    alone, alone_count = _cold(client, monkeypatch)
    _more_consoles(world, 12, game_id=_other_game(world), prefix='7')
    data, count = _cold(client, monkeypatch)
    print(f'MED outros psapp={psapp} {alone_count}->{count}')
    assert data == alone
    assert count == alone_count


@pytest.mark.parametrize('case', ['reserva', 'manutencao', 'sem_console', 'com_data'])
def test_resposta_igual_a_antiga_em_outros_estados(world, monkeypatch, case):
    _more_consoles(world, 2)
    client, url = login(make_user('estado588')), DETAIL
    if case == 'reserva':
        r = reserve(client, world, 10)
        assert r.status_code < 300 and pay(client, r.json()['id']).status_code == 200, r.text
    elif case in ('manutencao', 'sem_console'):
        with tx() as conn:
            conn.execute('update consoles set status=%s', ('maintenance' if case == 'manutencao' else 'offline',))
    else:
        url = DETAIL + '?date=' + at(2, 9).date().isoformat()
    with monkeypatch.context() as m:
        _old_path(m)
        old, _ = _cold(client, monkeypatch, url=url)
    new, _ = _cold(client, monkeypatch, url=url)
    assert new == old
