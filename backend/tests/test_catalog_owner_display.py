"""Exibição pública do proprietário nos cards e blocos de console (MEL-0076 etapa 1)."""
import json
from uuid import uuid4

from app.core import security, timeutil
from app.core.db import insert, tx
from app.services import catalog as catalog_service, scheduling
from conftest import Api, at, make_user

FORBIDDEN_PUBLIC_KEYS = {
    'owner_user_id',
    'full_name',
    'email',
    'phone',
    'telefone',
    'document',
    'cpf',
    'cnpj',
    'holder_document',
    'pix_key',
    'destination_enc',
    'password_hash',
}


def _walk_keys(obj) -> set[str]:
    keys: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            keys.add(str(k))
            keys.update(_walk_keys(v))
    elif isinstance(obj, list):
        for item in obj:
            keys.update(_walk_keys(item))
    return keys


def _assert_no_personal_data(payload, forbidden_values: list[str]) -> None:
    leaked_keys = _walk_keys(payload) & FORBIDDEN_PUBLIC_KEYS
    assert not leaked_keys, f'Chaves privadas expostas na API pública: {sorted(leaked_keys)}'
    serialized = json.dumps(payload, ensure_ascii=False)
    for value in forbidden_values:
        if value:
            assert value not in serialized, f'Dado pessoal vazou na API pública: {value!r}'


def _add_console(conn, world, code: str, name: str, game_id, owner_id=None, *, rate_paused: bool = False) -> dict:
    n = timeutil.now()
    c = insert(conn, 'consoles', {
        'code': code,
        'name': name,
        'platform_id': world['platform']['id'],
        'status': 'online',
        'agent_id': world['agent']['id'],
        'owner_user_id': owner_id,
    })
    insert(conn, 'console_connection_configs', {
        'console_id': c['id'],
        'method': 'simulated',
        'agent_id': world['agent']['id'],
        'connection_status': 'online',
        'video_validated_at': n,
        'audio_validated_at': n,
        'control_validated_at': n,
        'heartbeat_validated_at': n,
        'validated_at': n,
    })
    if owner_id is not None:
        insert(conn, 'owner_console_rates', {
            'console_id': c['id'],
            'min_minutes': 10,
            'max_minutes': 60,
            'rate_unit': 'minute',
            'rate_cents': 100,
            'paused': rate_paused,
        })
    conn.execute('update consoles set is_published=true where id=%s', (c['id'],))
    insert(conn, 'console_game_assignments', {
        'console_id': c['id'],
        'game_id': game_id,
        'starts_at': at(2, 8),
        'ends_at': at(2, 10),
    })
    return c


def _add_game(conn, world, slug: str, title: str, *, coming_soon: bool = False) -> dict:
    g = insert(conn, 'games', {
        'slug': slug,
        'title': title,
        'status': 'published',
        'is_demo': True,
        'min_minutes': 10,
        'max_minutes': 120,
        'is_coming_soon': coming_soon,
    })
    insert(conn, 'game_platforms', {'game_id': g['id'], 'platform_id': world['platform']['id']})
    return g


class _QueryRecorder:
    def __init__(self, conn):
        self._conn = conn
        self.queries: list[str] = []

    def execute(self, query, *args, **kwargs):
        self.queries.append(str(query))
        return self._conn.execute(query, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._conn, name)


def test_console_sem_dono_exibe_time_de_fora(world):
    api = Api()
    games = api.get('/catalog/games')
    assert games.status_code == 200, games.text
    card = next(item for item in games.json() if item['slug'] == 'gta-vi')
    assert card['owner_label'] == 'Time de Fora'
    _assert_no_personal_data(games.json(), [])

    home = api.get('/catalog/home')
    assert home.status_code == 200, home.text
    home_data = home.json()
    assert home_data['featured']['owner_label'] == 'Time de Fora'
    assert home_data['featured_games'][0]['owner_label'] == 'Time de Fora'
    _assert_no_personal_data(home_data, [])

    detail = api.get('/catalog/games/gta-vi')
    assert detail.status_code == 200, detail.text
    detail_data = detail.json()
    assert detail_data['owner_label'] == 'Time de Fora'
    assert len(detail_data['availability']['consoles']) == 1
    assert detail_data['availability']['consoles'][0]['owner_label'] == 'Time de Fora'
    _assert_no_personal_data(detail_data, [])


def test_console_com_dono_unico_exibe_username_sem_dados_pessoais(world):
    owner = make_user('dono_ps5', email='sigilo.dono@teste.com', roles=('client', 'owner'))
    doc = '12345678901'
    phone = '11999998888'
    with tx() as conn:
        conn.execute('update users set full_name=%s where id=%s', ('Maria Silva Privada', owner['id']))
        conn.execute('update consoles set owner_user_id=%s where id=%s', (owner['id'], world['console']['id']))
        insert(conn, 'owner_console_rates', {
            'console_id': world['console']['id'],
            'min_minutes': 10,
            'max_minutes': 60,
            'rate_unit': 'minute',
            'rate_cents': 100,
        })
        insert(conn, 'owner_payout_destinations', {
            'user_id': owner['id'],
            'kind': 'bank',
            'destination_enc': security.encrypt(json.dumps({
                'bank_code': '001',
                'branch': '1234',
                'account_number': '56789-0',
                'account_type': 'checking',
                'holder_document': doc,
                'phone': phone,
            })),
            'masked': 'Banco 001 · ••••-0',
        })
        # Segundo console do mesmo proprietário: no card continua exibindo o username único.
        _add_console(conn, world, 'PS5-02', 'PS5 nº 02', world['game']['id'], owner_id=owner['id'])

    forbidden = [str(owner['id']), 'Maria Silva Privada', 'sigilo.dono@teste.com', doc, phone]
    api = Api()

    games = api.get('/catalog/games').json()
    card = next(item for item in games if item['slug'] == 'gta-vi')
    assert card['owner_label'] == 'dono_ps5'
    _assert_no_personal_data(games, forbidden)

    home = api.get('/catalog/home').json()
    assert home['featured']['owner_label'] == 'dono_ps5'
    assert home['featured_games'][0]['owner_label'] == 'dono_ps5'
    _assert_no_personal_data(home, forbidden)

    detail = api.get('/catalog/games/gta-vi').json()
    assert detail['owner_label'] == 'dono_ps5'
    consoles = detail['availability']['consoles']
    assert len(consoles) == 2
    assert [c['owner_label'] for c in consoles] == ['dono_ps5', 'dono_ps5']
    _assert_no_personal_data(detail, forbidden)


def test_jogo_com_varios_donos_distintos_mostra_resumo_no_card_e_dono_por_console(world):
    owner_a = make_user('locador_alpha', email='alpha@teste.com', roles=('client', 'owner'))
    owner_b = make_user('locador_beta', email='beta@teste.com', roles=('client', 'owner'))
    with tx() as conn:
        # Jogo 1 (gta-vi): plataforma (Time de Fora) + owner_a
        _add_console(conn, world, 'PS5-A1', 'PS5 Alpha', world['game']['id'], owner_id=owner_a['id'])
        # Jogo 2: owner_a + owner_b (dois proprietários distintos)
        g2 = _add_game(conn, world, 'elden-ring', 'Elden Ring')
        _add_console(conn, world, 'PS5-A2', 'PS5 de Alpha', g2['id'], owner_id=owner_a['id'])
        _add_console(conn, world, 'PS5-B2', 'PS5 de Beta', g2['id'], owner_id=owner_b['id'])

    forbidden = [
        str(owner_a['id']), owner_a['full_name'], owner_a['email'],
        str(owner_b['id']), owner_b['full_name'], owner_b['email'],
    ]
    api = Api()

    cards = {item['slug']: item for item in api.get('/catalog/games').json()}
    assert cards['gta-vi']['owner_label'] == 'Vários proprietários'
    assert cards['elden-ring']['owner_label'] == 'Vários proprietários'
    _assert_no_personal_data(list(cards.values()), forbidden)

    detail_mixed = api.get('/catalog/games/gta-vi').json()
    assert detail_mixed['owner_label'] == 'Vários proprietários'
    by_name = {c['console_name']: c['owner_label'] for c in detail_mixed['availability']['consoles']}
    assert by_name == {'PS5 nº 01': 'Time de Fora', 'PS5 Alpha': 'locador_alpha'}
    _assert_no_personal_data(detail_mixed, forbidden)

    detail_two = api.get('/catalog/games/elden-ring').json()
    assert detail_two['owner_label'] == 'Vários proprietários'
    by_name_2 = {c['console_name']: c['owner_label'] for c in detail_two['availability']['consoles']}
    assert by_name_2 == {'PS5 de Alpha': 'locador_alpha', 'PS5 de Beta': 'locador_beta'}
    _assert_no_personal_data(detail_two, forbidden)


def test_jogo_sem_console_elegivel_e_em_breve_nao_exibem_proprietario(world):
    owner = make_user('dono_soon', roles=('client', 'owner'))
    with tx() as conn:
        unavailable = _add_game(conn, world, 'sem-console', 'Sem Console')
        # BUG-316: sem console elegível é indisponibilidade temporária; ausência
        # definitiva de vínculo deve remover a oferta, coberta na suíte própria.
        offline = _add_console(conn, world, 'PS5-OFF', 'PS5 Offline', unavailable['id'], owner_id=owner['id'])
        conn.execute("update consoles set status='offline' where id=%s", (offline['id'],))
        coming = _add_game(conn, world, 'jogo-em-breve', 'Jogo Em Breve', coming_soon=True)
        # Mesmo se houver console elegível vinculado, jogo "Em breve" não deve mostrar proprietário.
        _add_console(conn, world, 'PS5-SOON', 'PS5 Em Breve', coming['id'], owner_id=owner['id'])

    api = Api()
    cards = {item['slug']: item for item in api.get('/catalog/games').json()}
    assert cards['sem-console']['owner_label'] is None
    assert cards['jogo-em-breve']['coming_soon'] is True
    assert cards['jogo-em-breve']['owner_label'] is None

    home = api.get('/catalog/home').json()
    home_cards = {item['slug']: item for item in home['featured_games']}
    assert home_cards['sem-console']['owner_label'] is None
    assert home_cards['jogo-em-breve']['owner_label'] is None

    detail_none = api.get('/catalog/games/sem-console').json()
    assert detail_none['owner_label'] is None
    assert detail_none['availability']['consoles'] == []

    detail_soon = api.get('/catalog/games/jogo-em-breve').json()
    assert detail_soon['coming_soon'] is True
    assert detail_soon['owner_label'] is None


def test_console_com_dono_excluido_ou_sem_username_omite_nome_e_nao_usa_time_de_fora(world):
    deleted_owner = make_user('dono_excluido', email='excluido@teste.com', roles=('client', 'owner'))
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=%s where id=%s', (deleted_owner['id'], world['console']['id']))
        insert(conn, 'owner_console_rates', {
            'console_id': world['console']['id'],
            'min_minutes': 10,
            'max_minutes': 60,
            'rate_unit': 'minute',
            'rate_cents': 100,
        })
        conn.execute(
            "update users set deleted_at=%s, status='suspended', suspended_reason='Exclusão em teste' where id=%s",
            (timeutil.now(), deleted_owner['id']),
        )

    forbidden = [str(deleted_owner['id']), deleted_owner['full_name'], deleted_owner['email'], 'dono_excluido']
    api = Api()

    games = api.get('/catalog/games').json()
    card = next(item for item in games if item['slug'] == 'gta-vi')
    assert card['owner_label'] is None
    _assert_no_personal_data(games, forbidden)

    home = api.get('/catalog/home').json()
    assert home['featured']['owner_label'] is None
    assert home['featured_games'][0]['owner_label'] is None
    _assert_no_personal_data(home, forbidden)

    detail = api.get('/catalog/games/gta-vi').json()
    assert detail['owner_label'] is None
    assert len(detail['availability']['consoles']) == 1
    assert detail['availability']['consoles'][0]['owner_label'] is None
    _assert_no_personal_data(detail, forbidden)

    # Casos de borda diretos para username ausente ou em branco em console com dono.
    owner_uid = uuid4()
    assert scheduling.console_owner_label({'owner_user_id': owner_uid, 'owner_username': None}) is None
    assert scheduling.console_owner_label({'owner_user_id': owner_uid, 'owner_username': ''}) is None
    assert scheduling.console_owner_label({'owner_user_id': owner_uid, 'owner_username': '   '}) is None
    assert scheduling.game_owner_label([{'owner_user_id': owner_uid, 'owner_username': None}]) is None
    assert scheduling.console_owner_label({'owner_user_id': None, 'owner_username': None}) == 'Time de Fora'


def test_eligible_consoles_carrega_username_via_left_join_sem_consultas_extras_e_suporta_lock(world):
    owner = make_user('dono_join', roles=('client', 'owner'))
    with tx() as conn:
        _add_console(conn, world, 'PS5-JOIN', 'PS5 Join', world['game']['id'], owner_id=owner['id'])

    with tx() as conn:
        recorder = _QueryRecorder(conn)
        rows = scheduling.eligible_consoles(recorder, world['game']['id'])
        by_code = {r['code']: r['owner_username'] for r in rows}
        assert by_code == {'PS5-01': None, 'PS5-JOIN': 'dono_join'}
        users_queries = [q for q in recorder.queries if 'users' in q.lower()]
        assert len(users_queries) == 1
        assert 'left join users' in users_queries[0].lower()

        # Garante compatibilidade de LEFT JOIN users com FOR UPDATE OF c.
        locked = scheduling.eligible_consoles(conn, world['game']['id'], lock=True)
        assert {r['code']: r['owner_username'] for r in locked} == {'PS5-01': None, 'PS5-JOIN': 'dono_join'}

        # Montar o card não dispara consultas individuais em `from users`.
        card_recorder = _QueryRecorder(conn)
        card = catalog_service.card(card_recorder, world['game'])
        assert card['owner_label'] == 'Vários proprietários'
        assert not [q for q in card_recorder.queries if 'from users' in q.lower()]
