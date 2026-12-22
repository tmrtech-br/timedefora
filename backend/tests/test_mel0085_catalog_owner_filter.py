"""Testes do filtro por proprietário no catálogo público (/catalog/filters e /catalog/games)."""
import json

from app.core.db import insert, one, tx
from app.core import timeutil
from conftest import Api, at, make_user


def _genre(conn, name: str, slug: str):
    # `genres` não é limpa entre testes: outro arquivo do mesmo banco pode já ter criado o slug.
    return one(conn, """insert into genres(slug, name) values (%s, %s)
                        on conflict (slug) do update set name=excluded.name returning *""", (slug, name))


def _setup_owner_console(conn, *, owner_id, code: str, platform_id, agent_id, rate_cents: int = 100):
    now = timeutil.now()
    c = insert(
        conn,
        'consoles',
        {
            'code': code,
            'name': f'Console {code}',
            'platform_id': platform_id,
            'owner_user_id': owner_id,
            'status': 'online',
            'agent_id': agent_id,
        },
    )
    insert(
        conn,
        'console_connection_configs',
        {
            'console_id': c['id'],
            'method': 'simulated',
            'agent_id': agent_id,
            'connection_status': 'online',
            'video_validated_at': now,
            'audio_validated_at': now,
            'control_validated_at': now,
            'heartbeat_validated_at': now,
            'validated_at': now,
        },
    )
    conn.execute(
        """insert into owner_console_rates(console_id, min_minutes, max_minutes, rate_unit, rate_cents)
           values (%s, 10, 120, 'minute', %s)""",
        (c['id'], rate_cents),
    )
    # A publicação só é aceita depois da conexão validada.
    conn.execute('update consoles set is_published=true where id=%s', (c['id'],))
    return c


def test_catalog_owner_filter_one_and_multiple_owners_shared_game_and_empty_owner(world, freeze):
    freeze(at(2, 7, 0))
    owner_a = make_user('DonoAlfa', email='alfa.privado@teste.com', roles=('client', 'owner'))
    owner_b = make_user('DonoBeta', email='beta.privado@teste.com', roles=('client', 'owner'))
    owner_empty = make_user('DonoSemJogo', email='semjogo.privado@teste.com', roles=('client', 'owner'))
    not_owner = make_user('ClienteComum', email='comum@teste.com', roles=('client',))

    with tx() as conn:
        ps5 = world['platform']
        ps4 = one(conn, "select id from platforms where code='PS4'")
        agent_id = world['agent']['id']

        c_a = _setup_owner_console(conn, owner_id=owner_a['id'], code='OWN-A1', platform_id=ps5['id'], agent_id=agent_id, rate_cents=100)
        c_b = _setup_owner_console(conn, owner_id=owner_b['id'], code='OWN-B1', platform_id=ps4['id'], agent_id=agent_id, rate_cents=100)

        genre_acao = _genre(conn, 'Ação', 'acao')
        genre_corrida = _genre(conn, 'Corrida', 'corrida')

        g_only_a = insert(conn, 'games', {'slug': 'jogo-alfa', 'title': 'Jogo Alfa', 'status': 'published', 'is_demo': True, 'min_minutes': 10, 'max_minutes': 120})
        insert(conn, 'game_platforms', {'game_id': g_only_a['id'], 'platform_id': ps5['id']})
        insert(conn, 'game_genres', {'game_id': g_only_a['id'], 'genre_id': genre_acao['id']})
        insert(conn, 'console_game_assignments', {'console_id': c_a['id'], 'game_id': g_only_a['id'], 'starts_at': at(2, 8), 'ends_at': at(2, 10)})

        g_shared = insert(conn, 'games', {'slug': 'jogo-compartilhado', 'title': 'Jogo Compartilhado', 'status': 'published', 'is_demo': True, 'min_minutes': 10, 'max_minutes': 120})
        insert(conn, 'game_platforms', {'game_id': g_shared['id'], 'platform_id': ps5['id']})
        insert(conn, 'game_platforms', {'game_id': g_shared['id'], 'platform_id': ps4['id']})
        insert(conn, 'game_genres', {'game_id': g_shared['id'], 'genre_id': genre_corrida['id']})
        insert(conn, 'console_game_assignments', {'console_id': c_a['id'], 'game_id': g_shared['id'], 'starts_at': at(2, 8), 'ends_at': at(2, 10)})
        insert(conn, 'console_game_assignments', {'console_id': c_b['id'], 'game_id': g_shared['id'], 'starts_at': at(2, 8), 'ends_at': at(2, 10)})

    api = Api()

    # /catalog/filters lista todos os proprietários cadastrados (inclusive sem jogo), nunca clientes comuns
    filters_resp = api.get('/catalog/filters')
    assert filters_resp.status_code == 200
    filters_data = filters_resp.json()
    assert filters_data['owners'] == ['DonoAlfa', 'DonoBeta', 'DonoSemJogo']
    assert not_owner['username'] not in filters_data['owners']

    # Nenhum dado pessoal ou ID interno na resposta de /catalog/filters
    filters_blob = json.dumps(filters_data, ensure_ascii=False)
    for owner in (owner_a, owner_b, owner_empty):
        assert owner['email'] not in filters_blob
        assert owner['full_name'] not in filters_blob
        assert str(owner['id']) not in filters_blob

    # Sem filtro ("Todos"): exibe todos os jogos publicados (inclui o jogo da plataforma do fixture world)
    all_games = api.get('/catalog/games').json()
    assert {g['slug'] for g in all_games} == {'gta-vi', 'jogo-alfa', 'jogo-compartilhado'}
    by_slug = {g['slug']: g for g in all_games}
    assert by_slug['jogo-alfa']['owner_label'] == 'DonoAlfa'
    assert by_slug['jogo-compartilhado']['owner_label'] == 'Vários proprietários'

    # Filtro por DonoAlfa: traz jogo exclusivo de Alfa + jogo compartilhado com Beta
    alfa_games = api.get('/catalog/games', params={'owner': 'DonoAlfa'}).json()
    assert {g['slug'] for g in alfa_games} == {'jogo-alfa', 'jogo-compartilhado'}

    # Filtro por DonoBeta: traz apenas o jogo compartilhado
    beta_games = api.get('/catalog/games', params={'owner': 'DonoBeta'}).json()
    assert [g['slug'] for g in beta_games] == ['jogo-compartilhado']

    # Proprietário sem jogos: retorna lista vazia
    empty_games = api.get('/catalog/games', params={'owner': 'DonoSemJogo'}).json()
    assert empty_games == []

    # Combinável com os filtros existentes (gênero, busca, plataforma)
    combined_genre = api.get('/catalog/games', params={'owner': 'DonoAlfa', 'genre': 'Corrida'}).json()
    assert [g['slug'] for g in combined_genre] == ['jogo-compartilhado']

    combined_q = api.get('/catalog/games', params={'owner': 'DonoAlfa', 'q': 'Alfa'}).json()
    assert [g['slug'] for g in combined_q] == ['jogo-alfa']

    combined_none = api.get('/catalog/games', params={'owner': 'DonoBeta', 'genre': 'Ação'}).json()
    assert combined_none == []

    # Console offline não desvincula o jogo do proprietário
    with tx() as conn:
        conn.execute("update consoles set status='offline' where id=%s", (c_a['id'],))
    offline = api.get('/catalog/games', params={'owner': 'DonoAlfa'}).json()
    assert {g['slug'] for g in offline} == {'jogo-alfa', 'jogo-compartilhado'}

    # Nenhum dado pessoal ou ID interno exposto na resposta de /catalog/games
    games_blob = json.dumps(alfa_games, ensure_ascii=False)
    for owner in (owner_a, owner_b, owner_empty):
        assert owner['email'] not in games_blob
        assert owner['full_name'] not in games_blob
        assert str(owner['id']) not in games_blob
