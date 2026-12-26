"""Card 537: cache do catálogo público sem misturar dado de usuário, e gêneros só de jogos visíveis."""
import pytest

from app.core import public_cache
from app.core.db import insert, one, tx
from conftest import Api, login, make_user, pay, reserve

CDN = 'vercel-cdn-cache-control'


@pytest.fixture
def cache_on(monkeypatch):
    monkeypatch.setenv('PUBLIC_CACHE_TTL_SECONDS', '10')
    public_cache.clear()
    yield
    public_cache.clear()


def _genre(conn, game_id, name):
    gid = one(conn, '''insert into genres(slug, name) values (%s,%s)
        on conflict (slug) do update set name=excluded.name returning id''', (name.lower(), name))['id']
    conn.execute('insert into game_genres(game_id, genre_id) values (%s,%s)', (game_id, gid))


def test_filtro_lista_so_generos_de_jogos_visiveis(world):
    with tx() as conn:
        _genre(conn, world['game']['id'], 'Aventura')
        draft = insert(conn, 'games', {'slug': 'rascunho', 'title': 'Rascunho', 'status': 'draft'})
        _genre(conn, draft['id'], 'Racing')
        no_offer = insert(conn, 'games', {'slug': 'sem-oferta', 'title': 'Sem oferta', 'status': 'published'})
        _genre(conn, no_offer['id'], 'Shooter')
        soon = insert(conn, 'games', {'slug': 'em-breve', 'title': 'Em breve', 'status': 'published', 'is_coming_soon': True})
        _genre(conn, soon['id'], 'Corrida')
    api = Api()
    assert api.get('/catalog/filters').json()['genres'] == ['Aventura', 'Corrida']
    listed = {g for c in api.get('/catalog/games').json() for g in c['genres']}
    assert listed == {'Aventura', 'Corrida'}


def test_cdn_so_para_resposta_publica_de_visitante(world):
    api = Api()
    for path in ('/catalog/games', '/catalog/filters', '/features'):
        r = api.get(path)
        assert r.status_code == 200 and r.headers[CDN] == 'max-age=5, stale-while-revalidate=10', path
        assert r.headers['cache-control'] == 'no-store'  # o navegador não guarda
    logged = login(make_user('cdnuser'))
    for path in ('/catalog/games', '/catalog/filters', '/features'):
        assert CDN not in logged.get(path).headers, path
    for client in (api, logged):
        for path in ('/catalog/home', '/catalog/games/gta-vi', '/maintenance', '/health'):
            r = client.get(path)
            assert CDN not in r.headers and r.headers['cache-control'] == 'no-store', path


def test_fila_ao_vivo_e_dados_do_usuario_nao_ficam_em_cache(world, cache_on):
    anon = Api()
    assert anon.get('/catalog/home').json()['live_queue']['size'] == 0  # aquece o cache
    player, other = login(make_user('dono_fila')), login(make_user('outro'))
    assert player.put(f"/me/favorites/{world['game']['id']}").status_code < 300
    r = reserve(player, world, 10)
    assert r.status_code < 300, r.text
    assert pay(player, r.json()['id']).status_code == 200

    mine = player.get('/catalog/home').json()
    assert mine['live_queue']['size'] == 1 and mine['live_queue']['my_position'] == 1
    assert [c['slug'] for c in mine['sections']['favorites']] == ['gta-vi']
    for api in (other, anon):
        data = api.get('/catalog/home').json()
        assert data['live_queue']['size'] == 1 and data['live_queue']['my_position'] is None
        assert data['sections']['favorites'] == []
    assert 'recent' not in anon.get('/catalog/home').json()['sections']
    assert 'user_id' not in anon.get('/catalog/home').text


def test_cache_guarda_por_segundos_e_salvar_o_catalogo_descarta(world, cache_on):
    api = Api()
    assert api.get('/catalog/games').json()[0]['title'] == 'GTA VI'
    with tx() as conn:
        conn.execute("update games set title='Direto no banco' where id=%s", (world['game']['id'],))
    assert api.get('/catalog/games').json()[0]['title'] == 'GTA VI'  # ainda dentro do TTL
    with tx() as conn:
        from app.core.db import update
        update(conn, 'games', world['game']['id'], {'title': 'Pelo painel'})
    assert api.get('/catalog/games').json()[0]['title'] == 'Pelo painel'


def test_ordenar_nao_altera_a_lista_guardada(world, cache_on):
    with tx() as conn:
        insert(conn, 'games', {'slug': 'aaa', 'title': 'AAA', 'status': 'published', 'is_coming_soon': True})
    api = Api()
    default = [c['slug'] for c in api.get('/catalog/games').json()]
    assert [c['slug'] for c in api.get('/catalog/games?sort=title').json()] == ['aaa', 'gta-vi']
    assert [c['slug'] for c in api.get('/catalog/games').json()] == default


def test_home_dividida_parte_publica_na_cdn_e_fila_sempre_ao_vivo(world, cache_on):
    anon = Api()
    player = login(make_user('dono_partes'))
    assert player.put(f"/me/favorites/{world['game']['id']}").status_code < 300
    r = reserve(player, world, 10)
    assert r.status_code < 300, r.text
    assert pay(player, r.json()['id']).status_code == 200

    public = anon.get('/catalog/home?part=public')
    assert public.status_code == 200 and public.headers[CDN] == 'max-age=5, stale-while-revalidate=10'
    logged = player.get('/catalog/home?part=public')
    assert CDN not in logged.headers
    # A parte pública é a mesma com ou sem login: nada de fila, favoritos ou posição.
    assert logged.json() == public.json()
    assert 'live_queue' not in public.json() and 'server_time' not in public.json()
    assert public.json()['sections']['favorites'] == [] and 'recent' not in public.json()['sections']
    assert 'dono_partes' not in public.text

    mine = player.get('/catalog/home?part=live')
    theirs = anon.get('/catalog/home?part=live')
    for resp in (mine, theirs):
        assert CDN not in resp.headers and resp.headers['cache-control'] == 'no-store'
        assert set(resp.json()) == {'server_time', 'live_queue'}
    assert mine.json()['live_queue']['my_position'] == 1
    assert theirs.json()['live_queue']['my_position'] is None

    full = player.get('/catalog/home').json()
    assert full['live_queue'] == mine.json()['live_queue']
    assert {k: v for k, v in full.items() if k not in ('server_time', 'live_queue', 'sections')} == {
        k: v for k, v in public.json().items() if k != 'sections'}
    assert anon.get('/catalog/home?part=outra').status_code == 422
