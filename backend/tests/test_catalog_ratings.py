"""Testes de média de avaliações no catálogo (MEL-0084)."""
from datetime import timedelta

from app.core import timeutil
from app.core.db import insert, tx
from conftest import Api, admin_api, at, login, make_user


def _seed_session(conn, *, user_id, game_id, console_id, assignment_id, idx: int, ended: bool = True) -> str:
    start = at(2, 8) + timedelta(minutes=idx * 10)
    end = start + timedelta(minutes=10)
    res = insert(conn, 'reservations', {
        'user_id': user_id,
        'game_id': game_id,
        'console_id': console_id,
        'assignment_id': assignment_id,
        'code': f'RAT-{idx:04d}',
        'mode': 'scheduled',
        'status': 'completed' if ended else 'active',
        'minutes': 10,
        'starts_at': start,
        'ends_at': end,
        'blocked_until': end,
        'price_cents': 1000,
        'discount_cents': 0,
        'total_cents': 1000,
    })
    sess = insert(conn, 'game_sessions', {
        'reservation_id': res['id'],
        'user_id': user_id,
        'console_id': console_id,
        'status': 'ended' if ended else 'active',
        'contract_starts_at': start,
        'contract_ends_at': end,
        'end_reason': 'time_up' if ended else None,
        'ended_at': end if ended else None,
        'seconds_used': 600 if ended else 0,
        'input_device': 'gamepad',
        'adapter_method': 'simulated',
    })
    return str(sess['id'])


def _add_owner_console(conn, world, *, username: str, code: str, name: str) -> tuple[dict, dict, dict]:
    owner = make_user(username=username, roles=('client', 'owner'))
    n = timeutil.now()
    c = insert(conn, 'consoles', {
        'code': code,
        'name': name,
        'platform_id': world['platform']['id'],
        'owner_user_id': owner['id'],
        'status': 'online',
        'agent_id': world['agent']['id'],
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
    # A publicação só é aceita depois da conexão validada.
    conn.execute('update consoles set is_published=true where id=%s', (c['id'],))
    insert(conn, 'owner_console_rates', {
        'console_id': c['id'],
        'min_minutes': 10,
        'max_minutes': 120,
        'rate_unit': 'minute',
        'rate_cents': 100,
    })
    a = insert(conn, 'console_game_assignments', {
        'console_id': c['id'],
        'game_id': world['game']['id'],
        'starts_at': at(2, 8),
        'ends_at': at(2, 10),
    })
    return owner, c, a


def test_half_star_submission_and_validation(world):
    player = make_user('avaliador1')
    api = login(player)
    with tx() as conn:
        sid = _seed_session(
            conn,
            user_id=player['id'],
            game_id=world['game']['id'],
            console_id=world['console']['id'],
            assignment_id=world['assignment']['id'],
            idx=1,
        )

    assert api.post(f'/sessions/{sid}/feedback', json={'rating': 0.5, 'comment': ''}).status_code == 422
    assert api.post(f'/sessions/{sid}/feedback', json={'rating': 3.3, 'comment': ''}).status_code == 422
    assert api.post(f'/sessions/{sid}/feedback', json={'rating': 5.5, 'comment': ''}).status_code == 422

    r = api.post(f'/sessions/{sid}/feedback', json={'rating': 3.5, 'comment': 'Boa partida'})
    assert r.status_code == 201, r.text
    assert r.json()['rating'] == 3.5

    state = api.get(f'/sessions/{sid}/feedback')
    assert state.status_code == 200
    assert state.json()['can_rate'] is False
    assert state.json()['feedback']['rating'] == 3.5


def test_threshold_0_10_11_and_moderation(world):
    pub = Api()
    player = make_user('jogador_notas')
    admin, _ = admin_api('mod_admin')

    # 0 avaliações -> exibe 5.0
    cards = pub.get('/catalog/games').json()
    assert len(cards) == 1
    assert cards[0]['rating'] == 5.0
    assert cards[0]['rating_count'] == 0

    # 10 avaliações (todas 2.0) -> ainda exibe 5.0
    with tx() as conn:
        for i in range(10):
            sid = _seed_session(
                conn,
                user_id=player['id'],
                game_id=world['game']['id'],
                console_id=world['console']['id'],
                assignment_id=world['assignment']['id'],
                idx=i + 1,
            )
            insert(conn, 'session_feedback', {
                'session_id': sid,
                'user_id': player['id'],
                'rating': 2.0,
                'comment': f'ok {i}',
            })

    cards = pub.get('/catalog/games').json()
    assert cards[0]['rating'] == 5.0
    assert cards[0]['rating_count'] == 10

    # 11ª avaliação (4.5) -> média real: (10*2.0 + 4.5) / 11 = 2.227... -> 2.2
    with tx() as conn:
        sid_11 = _seed_session(
            conn,
            user_id=player['id'],
            game_id=world['game']['id'],
            console_id=world['console']['id'],
            assignment_id=world['assignment']['id'],
            idx=11,
        )
        fb_11 = insert(conn, 'session_feedback', {
            'session_id': sid_11,
            'user_id': player['id'],
            'rating': 4.5,
            'comment': 'comentário privado',
        })

    cards = pub.get('/catalog/games').json()
    assert cards[0]['rating'] == 2.2
    assert cards[0]['rating_count'] == 11
    # Nenhum dado de avaliador na resposta pública
    serialized = str(cards[0])
    assert str(player['id']) not in serialized
    assert player['username'] not in serialized
    assert 'comentário privado' not in serialized

    # Moderação oculta a 11ª avaliação -> volta para 10 válidas -> exibe 5.0
    mod = admin.patch(f"/admin/feedback/{fb_11['id']}", json={'hidden': True, 'reason': 'spam'})
    assert mod.status_code == 200, mod.text
    cards = pub.get('/catalog/games').json()
    assert cards[0]['rating'] == 5.0
    assert cards[0]['rating_count'] == 10


def test_two_owners_and_owner_filter(world):
    pub = Api()
    player = make_user('jogador_multi')

    with tx() as conn:
        # Remove console da plataforma do world para testar dois proprietários distintos no mesmo jogo
        conn.execute('update consoles set is_published=false where id=%s', (world['console']['id'],))
        owner_a, c_a, a_a = _add_owner_console(conn, world, username='PropAlfa', code='PS5-ALFA', name='PS5 Alfa')
        owner_b, c_b, a_b = _add_owner_console(conn, world, username='PropBeta', code='PS5-BETA', name='PS5 Beta')

        for i in range(11):
            sid_a = _seed_session(conn, user_id=player['id'], game_id=world['game']['id'], console_id=c_a['id'], assignment_id=a_a['id'], idx=100 + i)
            insert(conn, 'session_feedback', {'session_id': sid_a, 'user_id': player['id'], 'rating': 3.5, 'comment': ''})

            sid_b = _seed_session(conn, user_id=player['id'], game_id=world['game']['id'], console_id=c_b['id'], assignment_id=a_b['id'], idx=200 + i)
            insert(conn, 'session_feedback', {'session_id': sid_b, 'user_id': player['id'], 'rating': 4.5, 'comment': ''})

    # Sem filtro de proprietário: média das médias efetivas dos proprietários ((3.5 + 4.5) / 2 = 4.0)
    all_cards = pub.get('/catalog/games').json()
    assert len(all_cards) == 1
    assert all_cards[0]['rating'] == 4.0
    assert all_cards[0]['rating_count'] == 22

    # Com filtro de proprietário ativo (MEL-0085): mostra a média daquele proprietário
    alfa_cards = pub.get('/catalog/games', params={'owner': owner_a['username']}).json()
    assert len(alfa_cards) == 1
    assert alfa_cards[0]['rating'] == 3.5
    assert alfa_cards[0]['rating_count'] == 11

    beta_cards = pub.get('/catalog/games', params={'owner': owner_b['username']}).json()
    assert len(beta_cards) == 1
    assert beta_cards[0]['rating'] == 4.5
    assert beta_cards[0]['rating_count'] == 11


def test_admin_setting_disabled_hides_ratings(world):
    pub = Api()
    admin, _ = admin_api('cfg_admin')

    r = admin.put('/admin/settings/catalog_ratings_enabled', json={'value': False, 'reason': 'teste'})
    assert r.status_code == 200, r.text

    feat = pub.get('/features').json()
    assert feat['catalog_ratings_enabled'] is False

    home = pub.get('/catalog/home').json()
    assert home['featured_games'][0]['rating'] is None
    assert home['featured_games'][0]['rating_count'] is None

    games = pub.get('/catalog/games').json()
    assert games[0]['rating'] is None
    assert games[0]['rating_count'] is None

    detail = pub.get(f"/catalog/games/{world['game']['slug']}").json()
    assert detail['rating'] is None
    assert detail['rating_count'] is None
