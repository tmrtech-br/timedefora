"""P4: integração em PostgreSQL descartável; agente/Sony somente em memória."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from unittest.mock import Mock
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from app.core import timeutil
from app.core.db import all_, insert, one, tx
from app.core.deps import load_principal
from app.core.errors import AppError
from app.services import psapp_inventory as service, psapp_flow as flow, psapp_link as data, ps5_selection
from conftest import admin_api, enrollment_payload, login, make_user
from test_psapp_link_data import activate, link_world


@pytest.fixture
def inventory_world(link_world, monkeypatch):
    w = link_world
    _, state = activate(w)
    with tx() as conn:
        selection = ps5_selection.persist_resolved_selection('ab' * 32, w['console']['id'],
            w['account']['id'], destination='configuration', conn=conn)
        insert(conn, 'game_launch_scripts', {'console_id': w['console']['id'],
            'game_id': w['game']['id'], 'title_id': 'PPSA12345',
            'detection_approved_at': timeutil.now()})
        conn.execute("insert into global_settings(key,value) values ('psapp_link_enabled',%s)", (Jsonb(True),))
    send = Mock(return_value={'result': 'success', 'codes': ['PPSA12345']})
    monkeypatch.setattr(flow, '_send', send)
    monkeypatch.setattr(flow, '_transport', lambda *args: ('https://agent.invalid', 'synthetic-token'))
    return {**w, 'send': send, 'state': state, 'selection': selection}


def read(w, **kw):
    return service.games(w['p'], w['account']['id'], w['console']['id'], **kw)


@pytest.mark.parametrize('installed', [True, False])
def test_card326_periodic_refresh_renews_before_catalog_ttl(inventory_world, freeze, monkeypatch, installed):
    w = inventory_world
    cid = w['console']['id']
    with tx() as conn:
        conn.execute("update console_connection_configs set network_route='internet_psn' where console_id=%s", (cid,))
    read(w)
    w['send'].return_value = {'result': 'success', 'codes': ['PPSA12345'] if installed else []}
    def launch(console_id, *, proactive=False):
        assert proactive
        service.ensure_fresh(console_id, only_psn=True, proactive=True)
        return True
    monkeypatch.setattr(service, 'ensure_fresh_background', launch)
    freeze(timeutil.now() + timedelta(seconds=179))
    assert service.refresh_due() == 0
    freeze(timeutil.now() + timedelta(seconds=1))
    assert service.refresh_due() == 1
    assert w['send'].call_count == 2
    freeze(timeutil.now() + timedelta(seconds=121))  # > 5 min desde a leitura original
    with tx() as conn:
        latest = service._latest(conn, service._context(conn, w['account']['id'], cid))
        assert latest['result'] == 'success' and latest['fresh']
        from app.services.game_offerings import inventory_sql
        assert one(conn, f'''select {inventory_sql('c.id', 'g.id')} offered
            from consoles c cross join games g where c.id=%s and g.id=%s''',
            (cid, w['game']['id']))['offered'] is installed
    assert service.refresh_due() == 0


@pytest.mark.parametrize('excluded', ['disabled', 'lan', 'account', 'link', 'eligible'])
def test_card326_periodic_refresh_only_eligible_psn_contexts(inventory_world, freeze, monkeypatch, excluded):
    w = inventory_world
    cid = w['console']['id']
    with tx() as conn:
        conn.execute("update console_connection_configs set network_route='internet_psn' where console_id=%s", (cid,))
        if excluded == 'disabled':
            conn.execute("update global_settings set value='false' where key='psapp_link_enabled'")
        elif excluded == 'lan':
            conn.execute("update console_connection_configs set network_route='lan' where console_id=%s", (cid,))
        elif excluded == 'account':
            conn.execute("update psn_accounts set status='expired' where id=%s", (w['account']['id'],))
        elif excluded == 'link':
            data.mark_state(conn, w['account']['id'], 'revoked', expected_revision=w['state']['revision'])
    launch = Mock()
    monkeypatch.setattr(service, 'ensure_fresh_background', launch)
    freeze(timeutil.now() + timedelta(seconds=180))
    assert service.refresh_due() == (1 if excluded == 'eligible' else 0)
    if excluded == 'eligible':
        launch.assert_called_once_with(cid, proactive=True)
    else:
        launch.assert_not_called()


def test_card326_periodic_sony_failure_backs_off_and_keeps_success(inventory_world, freeze, monkeypatch, caplog):
    w = inventory_world
    cid = w['console']['id']
    with tx() as conn:
        conn.execute("update console_connection_configs set network_route='internet_psn' where console_id=%s", (cid,))
    read(w)
    monkeypatch.setattr(service, 'ensure_fresh_background',
        lambda console_id, **kw: (service.ensure_fresh(console_id, only_psn=True, **kw), True)[1])
    freeze(timeutil.now() + timedelta(seconds=180))
    w['send'].side_effect = RuntimeError('SECRET-TOKEN')
    assert service.refresh_due() == 1
    with tx() as conn:
        context = service._context(conn, w['account']['id'], cid)
        assert service._latest(conn, context)['result'] == 'unavailable'
        assert service._latest_success(conn, context)['codes'] == ['PPSA12345']
    freeze(timeutil.now() + timedelta(seconds=179))
    assert service.refresh_due() == 0
    assert w['send'].call_count == 2
    freeze(timeutil.now() + timedelta(seconds=1))
    w['send'].side_effect = None
    assert service.refresh_due() == 1
    assert w['send'].call_count == 3
    assert 'SECRET' not in caplog.text


def test_card324_first_assignment_waits_for_detection_and_inventory(inventory_world):
    from app.services import game_offerings
    w = inventory_world
    cid, gid = w['console']['id'], w['game']['id']
    with tx() as conn:
        # #328: o código do jogo precisa estar mapeado e instalado; só a detecção fica pendente.
        conn.execute('update game_launch_scripts set detection_approved_at=null where console_id=%s', (cid,))
        conn.execute('delete from console_game_assignments where console_id=%s', (cid,))
        conn.execute("update console_connection_configs set method='remote_play_native', network_route='internet_psn' where console_id=%s", (cid,))
    read(w)
    api, _ = admin_api('card324_admin')
    result = api.post('/admin/assignments', json={'console_id': str(cid), 'game_id': str(gid),
        'starts_at': timeutil.now().isoformat(), 'ends_at': (timeutil.now()+timedelta(hours=2)).isoformat()})
    assert result.status_code == 201, result.text
    assert api.get(f'/admin/consoles/{cid}/launch-scripts').json()['games'][0]['game_id'] == str(gid)
    with tx() as conn:
        def offered():
            return one(conn, f'''select {game_offerings.recognized_sql()} offered
                from console_game_assignments a where a.id=%s''', (result.json()['id'],))['offered']
        assert not offered()
        conn.execute('update game_launch_scripts set detection_approved_at=%s where console_id=%s', (timeutil.now(), cid))
        assert offered()
        conn.execute('update psapp_links set revision=revision+1 where psn_account_id=%s', (w['account']['id'],))
        assert not offered()


@pytest.mark.parametrize('payload,outcome', [({'result': 'success', 'codes': []}, 'success'),
    ({'result': 'unavailable', 'codes': []}, 'unavailable'), ({'result': 'invalid', 'codes': []}, 'invalid'),
    ({'result': 'success', 'codes': ['secret']}, 'invalid')])
def test_outcomes_persist_without_erasing_choices(inventory_world, payload, outcome):
    w = inventory_world
    w['send'].return_value = payload
    result = read(w)
    assert result['result'] == outcome and result['games'] == []
    assert not {'duid', 'selection_id', 'vault_ref', 'account_id'} & result.keys()
    with tx() as conn:
        snapshot = one(conn, 'select * from psapp_inventory_snapshots where psn_account_id=%s', (w['account']['id'],))
        assert snapshot['result'] == outcome and snapshot['codes'] == []
        assert one(conn, 'select id from console_game_assignments where id=%s', (w['assignment']['id'],))
        with pytest.raises(AppError):
            service.require_game(conn, w['console']['id'], w['game']['id'])


def test_cache_expiration_cooldown_and_revalidation_at_save(inventory_world, freeze):
    w = inventory_world
    captured = read(w)
    assert captured['games'][0]['id'] == w['game']['id']
    assert captured['captured_at'] == timeutil.now()
    assert read(w)['result'] == 'success'
    assert w['send'].call_count == 1
    with pytest.raises(AppError) as exc:
        read(w, refresh=True)
    assert exc.value.code == 'psapp_inventory_cooldown'
    with tx() as conn:
        service.require_game(conn, w['console']['id'], w['game']['id'])
    freeze(timeutil.now() + timedelta(minutes=5))
    with tx() as conn:
        with pytest.raises(AppError) as exc:
            service.require_game(conn, w['console']['id'], w['game']['id'])
        assert exc.value.code == 'psapp_inventory_expired'
    read(w)
    assert w['send'].call_count == 2


def test_unknown_ambiguous_and_unapproved_mapping(inventory_world):
    w = inventory_world
    with tx() as conn:
        other = insert(conn, 'games', {'title': 'Different edition', 'slug': 'different-edition', 'status': 'published'})
        insert(conn, 'game_platforms', {'game_id': other['id'], 'platform_id': w['platform']['id']})
        insert(conn, 'game_launch_scripts', {'console_id': w['console']['id'], 'game_id': other['id'],
            'title_id': 'PPSA12345', 'detection_approved_at': timeutil.now()})
    w['send'].return_value = {'result': 'success', 'codes': ['PPSA12345', 'PPSA99999', 'PCJS12345']}
    result = read(w)
    assert result['games'] == []
    assert result['pending'] == [{'code': 'PCJS12345', 'reason': 'unknown'},
                                  {'code': 'PPSA12345', 'reason': 'ambiguous'},
                                  {'code': 'PPSA99999', 'reason': 'unknown'}]
    with tx() as conn:
        conn.execute('update game_launch_scripts set detection_approved_at=null')
    # #328: código mapeado sem detecção aprovada continua vinculável; aqui o código está duplicado em 2 jogos.
    pending = read(w)['pending']
    assert {p['code']: p['reason'] for p in pending} == {
        'PCJS12345': 'unknown', 'PPSA12345': 'ambiguous', 'PPSA99999': 'unknown'}


def test_revocation_invalidates_existing_cache(inventory_world):
    w = inventory_world
    read(w)
    with tx() as conn:
        data.mark_state(conn, w['account']['id'], 'revoked', expected_revision=w['state']['revision'])
    with pytest.raises(AppError):
        read(w)
    with tx() as conn:
        with pytest.raises(AppError):
            service.require_game(conn, w['console']['id'], w['game']['id'])


@pytest.mark.parametrize('mutation', ['revocation', 'selection'])
def test_concurrent_refresh_is_serialized_and_context_change_discards_response(inventory_world, mutation):
    w = inventory_world
    entered, release = Event(), Event()
    def send(*args):
        entered.set()
        assert release.wait(10)
        return {'result': 'success', 'codes': ['PPSA12345']}
    w['send'].side_effect = send
    # Chamada interna usa o mesmo caminho de captura após seleção/vínculo, sem
    # reter a trava de autorização de uma sessão HTTP durante esta corrida.
    def capture():
        with tx() as conn:
            return service._read(conn, w['account']['id'], w['console']['id'])
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(capture)
        try:
            assert entered.wait(5)
            with pytest.raises(AppError) as exc:
                capture()
            assert exc.value.code == 'psapp_inventory_busy'
            with tx() as conn:
                if mutation == 'revocation':
                    data.mark_state(conn, w['account']['id'], 'revoked', expected_revision=w['state']['revision'])
                else:
                    conn.execute('update ps5_console_selections set invalidated_at=clock_timestamp() where id=%s',
                                 (w['selection']['selection_id'],))
        finally:
            release.set()
        with pytest.raises(AppError):
            future.result(timeout=10)
    with tx() as conn:
        assert not one(conn, 'select id from psapp_inventory_snapshots where psn_account_id=%s', (w['account']['id'],))


def test_http_admin_operator_flag_and_csrf(inventory_world):
    w = inventory_world
    api, _ = admin_api('inventory_admin')
    path = f"/admin/psn-accounts/{w['account']['id']}/games?console_id={w['console']['id']}"
    result = api.get(path)
    assert result.status_code == 200, result.text
    assert 'ab' * 32 not in result.text
    refresh = path.replace('/games?', '/games/refresh?')
    assert api.c.post(refresh, json={}).status_code == 403
    assert api.post(refresh, json={}).status_code == 429
    operator, _ = admin_api('inventory_operator', role='operator')
    assert operator.get(path).status_code == 403
    assert operator.post(refresh, json={}).status_code == 403
    rows = operator.get('/admin/psn-accounts').json()
    assert rows and set(rows[0]) == {'id', 'status', 'last_check_at', 'app_link_status'}
    with tx() as conn:
        conn.execute("update global_settings set value='false' where key='psapp_link_enabled'")
    assert api.get(path).status_code == 404


def test_owner_cross_account_and_console_scope(inventory_world):
    w = inventory_world
    owner = make_user('inventory_owner', roles=('owner',))
    api = login(owner)
    from app.services import auth
    import pyotp
    p = load_principal(api.c.cookies.get('lp_session'))
    secret = auth.mfa_setup(p.user_id, p.username)['secret']
    auth.mfa_confirm(p.user_id, p.session_id, pyotp.TOTP(secret).at(timeutil.now()))
    policy = api.get('/owner/terms').json()
    assert api.post('/owner/enrollment', json=enrollment_payload(policy)).status_code == 200
    path = f"/owner/psn-accounts/{w['account']['id']}/games?console_id={w['console']['id']}"
    assert api.get(path).status_code == 404
    assert api.post(path.replace('/games?', '/games/refresh?'), json={}).status_code == 404
    with tx() as conn:
        own_account = insert(conn, 'psn_accounts', {'agent_id': w['agent']['id'],
            'label': 'Own account', 'owner_user_id': owner['id'], 'status': 'linked',
            'account_id': '999', 'online_id': 'Other_1'})
    # Conta própria não autoriza console da plataforma/outro titular.
    own_path = path.replace(str(w['account']['id']), str(own_account['id']))
    assert api.get(own_path).status_code == 404
    assert api.post(own_path.replace('/games?', '/games/refresh?'), json={}).status_code == 404
    assert w['send'].call_count == 0
    # A mesma conta, agora com console próprio, tem acesso e atualiza na seleção.
    with tx() as conn:
        conn.execute('update psn_accounts set account_id=%s where id=%s', ('12345', own_account['id']))
        own_console = insert(conn, 'consoles', {'code': 'OWNER-INV', 'name': 'Own PS5',
            'platform_id': w['platform']['id'], 'owner_user_id': owner['id'], 'agent_id': w['agent']['id']})
        insert(conn, 'console_connection_configs', {'console_id': own_console['id'],
            'method': 'simulated', 'psn_account_id': own_account['id'], 'agent_id': w['agent']['id']})
    activate({**w, 'account': own_account})
    with tx() as conn:
        ps5_selection.persist_resolved_selection('cd' * 32, own_console['id'], own_account['id'],
            destination='configuration', conn=conn)
    assert w['send'].call_count == 1  # callback após commit; cache já capturado.
    own_path = own_path.replace(str(w['console']['id']), str(own_console['id']))
    result = api.get(own_path)
    assert result.status_code == 200, result.text
    assert result.json()['games'][0]['id'] == str(w['game']['id'])
    assert api.post(own_path.replace('/games?', '/games/refresh?'), json={}).status_code == 429
    result = api.get(f"/owner/consoles/{own_console['id']}/games")
    assert result.status_code == 200 and result.json()['inventory']['result'] == 'success'
    assert result.json()['inventory']['psn_account_id'] == str(own_account['id'])
    with tx() as conn:
        conn.execute('update auth_sessions set mfa_verified_at=null where user_id=%s', (owner['id'],))
    assert api.get(own_path).status_code == 403


def _linkable_world(w, scripts_approved=False):
    cid = w['console']['id']
    with tx() as conn:
        conn.execute('update game_launch_scripts set detection_approved_at=%s where console_id=%s',
                     (timeutil.now() if scripts_approved else None, cid))
        conn.execute('delete from console_game_assignments where console_id=%s', (cid,))
        conn.execute("update console_connection_configs set method='remote_play_native', network_route='internet_psn' where console_id=%s", (cid,))
    return cid


def _assign(api, cid, gid):
    return api.post('/admin/assignments', json={'console_id': str(cid), 'game_id': str(gid),
        'starts_at': timeutil.now().isoformat(), 'ends_at': (timeutil.now()+timedelta(hours=2)).isoformat()})


def test_card328_only_installed_and_mapped_games_are_linkable(inventory_world):
    w = inventory_world
    cid = _linkable_world(w)
    with tx() as conn:   # GTA VI: está no catálogo, mas sem código e fora do inventário
        gta = insert(conn, 'games', {'title': 'GTA VI', 'slug': 'gta-vi-328', 'status': 'published'})
        insert(conn, 'game_platforms', {'game_id': gta['id'], 'platform_id': w['platform']['id']})
        off = insert(conn, 'games', {'title': 'Mapped not installed', 'slug': 'mapped-off-328', 'status': 'published'})
        insert(conn, 'game_platforms', {'game_id': off['id'], 'platform_id': w['platform']['id']})
        insert(conn, 'game_launch_scripts', {'console_id': cid, 'game_id': off['id'], 'title_id': 'PPSA55555'})
    view = read(w)
    assert [(g['id'], g['detected']) for g in view['games']] == [(w['game']['id'], False)]
    api, _ = admin_api('card328_admin')
    for game, code in ((gta, 'psapp_game_unmapped'), (off, 'psapp_game_not_installed')):
        result = _assign(api, cid, game['id'])
        assert result.status_code == 409 and result.json()['code'] == code, result.text
    assert _assign(api, cid, w['game']['id']).status_code == 201   # instalado + mapeado, detecção pendente


def test_card328_register_uninstalled_code_creates_draft_and_links(inventory_world):
    w = inventory_world
    cid = _linkable_world(w)
    w['send'].return_value = {'result': 'success', 'codes': ['PPSA12345', 'PPSA77777']}
    assert read(w, refresh=True)['pending'] == [{'code': 'PPSA77777', 'reason': 'unknown'}]
    api, _ = admin_api('card328_admin2')
    path = f"/admin/psn-accounts/{w['account']['id']}/games/register?console_id={cid}"
    assert api.post(path, json={'code': 'PPSA99999', 'title': 'Not installed'}).status_code == 409
    assert api.post(path, json={'code': 'PPSA12345', 'title': 'Already mapped'}).status_code == 409
    assert api.post(path, json={'code': 'PPSA77777', 'title': ''}).status_code in (409, 422)
    # #345: nunca salvar cadastro quase vazio (só título/slug ou sem dados mínimos completos).
    almost_empty = api.post(path, json={'code': 'ppsa77777', 'title': 'FIFA 27'})
    assert almost_empty.status_code == 422, almost_empty.text
    assert almost_empty.json()['code'] == 'incomplete_game_registration'
    created = api.post(path, json={
        'code': 'ppsa77777',
        'title': 'FIFA 27',
        'slug': 'fifa-27',
        'short_description': 'Simulador oficial de futebol de nova geração.',
        'description': 'Partidas rápidas, ligas internacionais e modo carreira completo no PS5.',
        'cover_url': 'https://img.example/f.png',
        'banner_url': 'https://img.example/f-banner.png',
        'trailer_url': 'https://www.youtube.com/watch?v=abc12345',
        'age_rating': 'L',
        'release_date': '2026-09-25',
        'genres': ['Esporte', 'Simulação'],
        'platform_codes': ['PS5'],
        'min_minutes': 15,
        'max_minutes': 120,
    })
    assert created.status_code == 201, created.text
    assert created.json()['status'] == 'draft'
    with tx() as conn:
        row = one(conn, 'select title_id, detection_approved_at from game_launch_scripts where game_id=%s', (created.json()['id'],))
        assert row == {'title_id': 'PPSA77777', 'detection_approved_at': None}
        saved = one(conn, 'select slug, short_description, description, cover_url, banner_url, age_rating from games where id=%s',
                    (created.json()['id'],))
        assert saved['slug'] == 'fifa-27'
        assert saved['short_description'] == 'Simulador oficial de futebol de nova geração.'
        assert saved['banner_url'] == 'https://img.example/f-banner.png'
        assert saved['age_rating'] == 'L'
        genres = all_(conn, 'select ge.name from game_genres gg join genres ge on ge.id=gg.genre_id where gg.game_id=%s order by ge.name',
                      (created.json()['id'],))
        assert [g['name'] for g in genres] == ['Esporte', 'Simulação']
    view = read(w)
    assert view['pending'] == []
    assert {g['title']: g['detected'] for g in view['games']}['FIFA 27'] is False
    assert _assign(api, cid, created.json()['id']).status_code == 201


def test_card345_pending_unknown_resolves_name_and_cover_from_catalog(inventory_world, monkeypatch):
    """#345: Jogos instalados sem cadastro resolvem nome e capa via catálogo (mockado), mantendo o código."""
    from app.services import title_catalog
    title_catalog.clear_metadata_cache()
    monkeypatch.setenv('TITLE_CODE_LOOKUP_ENABLED', 'true')

    def fake_request(method, url, headers, data):
        if url == 'https://store.playstation.com/store/api/chihiro/00_09_000/container/BR/pt/999/PPSA77777_00':
            return 200, {
                'name': 'Astro Bot',
                'images': [{'type': 1, 'url': 'https://image.api.playstation.com/astro-cover.jpg'}],
            }, {}
        return 404, {}, {}

    monkeypatch.setattr(title_catalog, '_request', fake_request)
    futures = _collect_code_lookups(monkeypatch, title_catalog)
    w = inventory_world
    cid = _linkable_world(w)
    w['send'].return_value = {'result': 'success', 'codes': ['PPSA77777', 'PPSA66666']}
    api, _ = admin_api('card345_admin')
    resp = api.get(f"/admin/psn-accounts/{w['account']['id']}/games?console_id={cid}")
    assert resp.status_code == 200, resp.text
    for future in futures:
        future.result(timeout=3)
    resp = api.get(f"/admin/psn-accounts/{w['account']['id']}/games?console_id={cid}")
    assert resp.status_code == 200, resp.text
    pending = {item['code']: item for item in resp.json()['pending']}
    assert pending['PPSA77777'] == {
        'code': 'PPSA77777',
        'reason': 'unknown',
        'name': 'Astro Bot',
        'cover_url': 'https://image.api.playstation.com/astro-cover.jpg',
    }
    assert pending['PPSA66666'] == {'code': 'PPSA66666', 'reason': 'unknown'}
    # Valida limite max_length das listas no schema RegisterGameIn
    reg_path = f"/admin/psn-accounts/{w['account']['id']}/games/register?console_id={cid}"
    assert api.post(reg_path, json={'code': 'PPSA77777', 'title': 'Too Many', 'genres': [f'G{i}' for i in range(31)]}).status_code == 422
    assert api.post(reg_path, json={'code': 'PPSA77777', 'title': 'Too Many', 'platform_codes': ['PS5'] * 11}).status_code == 422
    title_catalog.clear_metadata_cache()


def _collect_code_lookups(monkeypatch, catalog):
    futures = []
    schedule = catalog.schedule_title_code_lookup

    def collect(code):
        future = schedule(code)
        if future is not None:
            futures.append(future)
        return future

    monkeypatch.setattr(catalog, 'schedule_title_code_lookup', collect)
    return futures


@pytest.mark.parametrize('found', [True, False])
def test_card351_owner_listing_resolves_in_background_with_limits_and_cache(owner_draft_world, monkeypatch, found):
    """#351: Sony permitida fora da resposta; cache positivo/negativo evita novas consultas."""
    from app.services import title_catalog
    title_catalog.clear_metadata_cache()
    monkeypatch.setenv('TITLE_CODE_LOOKUP_ENABLED', 'true')
    external_calls = []
    started, release = Event(), Event()
    monkeypatch.delenv('IGDB_CLIENT_ID', raising=False)
    monkeypatch.delenv('IGDB_CLIENT_SECRET', raising=False)

    def fake_external(method, url, headers, data, *, timeout):
        external_calls.append((url, timeout))
        started.set()
        assert release.wait(timeout=5), 'O teste deve liberar a Sony após receber a listagem'
        if not found:
            return 404, {}, {}
        return 200, {'name': 'External Name', 'images': [{'type': 1, 'url': 'https://image.api.playstation.com/ext.jpg'}]}, {}

    monkeypatch.setattr(title_catalog, '_http_call', fake_external)
    futures = _collect_code_lookups(monkeypatch, title_catalog)
    w, api, user = owner_draft_world
    from app.services import auth
    import pyotp
    p = load_principal(api.c.cookies.get('lp_session'))
    secret = auth.mfa_setup(p.user_id, p.username)['secret']
    auth.mfa_confirm(p.user_id, p.session_id, pyotp.TOTP(secret).at(timeutil.now()))
    with tx() as conn:
        conn.execute('set local session_replication_role = replica')
        conn.execute('update psn_accounts set owner_user_id=%s where id=%s', (user['id'], w['account']['id']))

    path = f"/owner/psn-accounts/{w['account']['id']}/games?console_id={w['console']['id']}"
    try:
        cold = api.get(path)
        assert cold.status_code == 200, cold.text
        assert started.wait(timeout=2)
        assert not release.is_set()  # Resposta concluída enquanto a Sony permanece bloqueada.
        assert cold.json()['metadata_pending'] is True
        assert cold.json()['pending'] == [{'code': 'PPSA77777', 'reason': 'unknown'}]
    finally:
        release.set()
        for future in futures:
            future.result(timeout=3)

    # Número exato de chamadas, ordem de regiões e timeout compartilhado.
    expected_locales = title_catalog.SONY_STORE_LOCALES[:1] if found else title_catalog.SONY_STORE_LOCALES
    assert len(external_calls) == len(expected_locales)
    for (url, timeout), (region, lang) in zip(external_calls, expected_locales):
        assert url == f'https://store.playstation.com/store/api/chihiro/00_09_000/container/{region}/{lang}/999/PPSA77777_00'
        assert 0 < timeout <= title_catalog.CODE_LOOKUP_TIMEOUT
    assert all(b[1] <= a[1] for a, b in zip(external_calls, external_calls[1:]))
    hit, cached = title_catalog.get_cached_title_by_code('PPSA77777')
    assert hit
    assert (cached['name'] if found else cached) == ('External Name' if found else None)
    calls_before = len(external_calls)
    warm = api.get(path)
    assert warm.status_code == 200, warm.text
    assert len(external_calls) == calls_before
    assert warm.json()['pending'] == ([{
        'code': 'PPSA77777',
        'reason': 'unknown',
        'name': 'External Name',
        'cover_url': 'https://image.api.playstation.com/ext.jpg',
    }] if found else [{'code': 'PPSA77777', 'reason': 'unknown'}])
    assert not warm.json().get('metadata_pending')
    title_catalog.clear_metadata_cache()


def test_card328_expired_list_renews_once_and_paid_preparation_uses_last_success(inventory_world, freeze, caplog):
    w = inventory_world
    cid, gid = w['console']['id'], w['game']['id']
    read(w)
    freeze(timeutil.now() + timedelta(minutes=6))
    with tx() as conn:
        with pytest.raises(AppError) as exc:
            service.require_game(conn, cid, gid)
        assert exc.value.code == 'psapp_inventory_expired'
    service.ensure_fresh(cid)
    assert w['send'].call_count == 2
    with tx() as conn:
        service.require_game(conn, cid, gid, allow_pending=True)
    # Renovação seguinte falha (Sony fora): reserva já paga usa o último sucesso; nova reserva não.
    freeze(timeutil.now() + timedelta(minutes=6))
    w['send'].side_effect = RuntimeError('token=SECRET-TOKEN duid=SECRET-DUID')
    caplog.set_level('INFO')
    service.ensure_fresh(cid)
    assert w['send'].call_count == 3
    service.ensure_fresh(cid)   # cooldown da falha: não bate de novo na Sony
    assert w['send'].call_count == 3
    with tx() as conn:
        with pytest.raises(AppError) as exc:
            service.require_game(conn, cid, gid, allow_pending=True)
        assert exc.value.code == 'psapp_inventory_unavailable'
        service.require_game(conn, cid, gid, allow_pending=True, allow_stale=True)
    logs = caplog.text
    assert 'RuntimeError' in logs and 'SECRET' not in logs and str(w['account']['id']) not in logs


@pytest.mark.parametrize('newer_result', [None, 'unavailable', 'success'])
def test_card326_prepare_paid_reservation_with_expired_success(inventory_world, freeze, newer_result):
    """Preparo real em PostgreSQL: falha mais nova não apaga sucesso; sucesso vazio prevalece."""
    from app.services import sessions
    from conftest import at
    w = inventory_world
    freeze(at(2, 8))
    with tx() as conn:
        conn.execute("update console_connection_configs set network_route='internet_psn' where console_id=%s",
                     (w['console']['id'],))
    read(w)
    freeze(timeutil.now() + timedelta(minutes=6))
    if newer_result:
        w['send'].return_value = {'result': newer_result, 'codes': []}
        assert read(w)['result'] == newer_result
    with tx() as conn:
        n = timeutil.now()
        reservation = insert(conn, 'reservations', {
            'code': 'INV-' + uuid4().hex[:8], 'user_id': w['user']['id'],
            'game_id': w['game']['id'], 'console_id': w['console']['id'],
            'assignment_id': w['assignment']['id'], 'mode': 'scheduled', 'minutes': 10,
            'starts_at': n, 'ends_at': n + timedelta(minutes=10),
            'blocked_until': n + timedelta(minutes=10), 'status': 'confirmed',
            'confirmed_at': n, 'price_cents': 100, 'discount_cents': 0, 'total_cents': 100})
    sent = w['send'].call_count
    with tx() as conn:
        if newer_result == 'success':
            with pytest.raises(AppError) as exc:
                sessions.prepare_session(conn, reservation)
            assert exc.value.code == 'psapp_game_not_installed'
            assert not one(conn, 'select 1 from game_sessions where reservation_id=%s', (reservation['id'],))
        else:
            session = sessions.prepare_session(conn, reservation)
            assert session['status'] == 'ready'
            assert session['reservation_id'] == reservation['id']
            assert one(conn, 'select status from reservations where id=%s', (reservation['id'],))['status'] == 'active'
    assert w['send'].call_count == sent   # Sony não bloqueia a transação/trava do preparo.


@pytest.mark.parametrize('reason', ['link_expired', 'sony_unavailable', 'cooldown', 'agent_unavailable'])
def test_card327_refresh_reason_survives_cached_read_and_cooldown(inventory_world, reason):
    w = inventory_world
    w['send'].return_value = {'result': 'unavailable', 'codes': [], 'reason': reason}
    first = read(w)
    assert first['reason'] == reason
    assert read(w)['reason'] == reason
    assert w['send'].call_count == 1
    with pytest.raises(AppError) as exc:
        read(w, refresh=True)
    assert exc.value.code == 'psapp_inventory_cooldown'
    assert w['send'].call_count == 1


def test_card327_admin_assignment_renews_expired_inventory_automatically(inventory_world, freeze):
    w = inventory_world
    read(w)
    freeze(timeutil.now() + timedelta(minutes=6))
    api, _ = admin_api('inventory_auto_refresh')
    n = timeutil.now()
    result = api.post('/admin/assignments', json={
        'console_id': str(w['console']['id']), 'game_id': str(w['game']['id']),
        'starts_at': n.isoformat(), 'ends_at': (n + timedelta(minutes=30)).isoformat()})
    assert result.status_code == 201, result.text
    assert w['send'].call_count == 2
    assert read(w)['result'] == 'success'
    assert w['send'].call_count == 2


def test_card328_stale_inventory_has_age_ceiling(inventory_world, freeze):
    w = inventory_world
    cid, gid = w['console']['id'], w['game']['id']
    read(w)
    w['send'].return_value = {'result': 'unavailable', 'codes': []}
    freeze(timeutil.now() + timedelta(hours=23))
    service.ensure_fresh(cid)
    with tx() as conn:
        service.require_game(conn, cid, gid, allow_pending=True, allow_stale=True)
    freeze(timeutil.now() + timedelta(hours=2))   # 25 h desde o último sucesso
    service.ensure_fresh(cid)
    with tx() as conn:
        with pytest.raises(AppError) as exc:
            service.require_game(conn, cid, gid, allow_pending=True, allow_stale=True)
        assert exc.value.code in ('psapp_inventory_unavailable', 'psapp_inventory_expired')


def test_card328_background_renewal_never_blocks_and_is_deduplicated(inventory_world, monkeypatch):
    w = inventory_world
    started, release, done = Event(), Event(), Event()
    calls = []
    def slow(console_id, **kw):
        calls.append(kw)
        started.set()
        release.wait(5)
        done.set()
    monkeypatch.setattr(service, 'ensure_fresh', slow)
    t0 = timeutil.now()
    service.ensure_fresh_background(w['console']['id'])
    assert started.wait(5)
    service.ensure_fresh_background(w['console']['id'])   # já renovando: não cria outra
    release.set()
    assert done.wait(5)
    assert calls == [{'only_psn': True}]


def test_card328_lan_console_is_not_renewed_for_play(inventory_world):
    w = inventory_world
    with tx() as conn:
        conn.execute("update console_connection_configs set network_route='lan' where console_id=%s", (w['console']['id'],))
    service.ensure_fresh(w['console']['id'], only_psn=True)
    assert w['send'].call_count == 0


def test_card328_foreign_owner_cannot_trigger_renewal_on_other_console(inventory_world):
    w = inventory_world
    owner = make_user('card328_foreign_owner', roles=('owner',))
    api = login(owner)
    from app.services import auth
    import pyotp
    p = load_principal(api.c.cookies.get('lp_session'))
    secret = auth.mfa_setup(p.user_id, p.username)['secret']
    auth.mfa_confirm(p.user_id, p.session_id, pyotp.TOTP(secret).at(timeutil.now()))
    assert api.post('/owner/enrollment', json=enrollment_payload(api.get('/owner/terms').json())).status_code == 200
    response = api.post(f"/owner/consoles/{w['console']['id']}/games", json={'game_id': str(w['game']['id']),
        'starts_at': timeutil.now().isoformat(), 'ends_at': (timeutil.now() + timedelta(hours=2)).isoformat()})
    assert response.status_code == 404
    assert w['send'].call_count == 0


def test_card328_concurrent_registration_of_same_code_creates_one_mapping(inventory_world):
    w = inventory_world
    cid = _linkable_world(w)
    w['send'].return_value = {'result': 'success', 'codes': ['PPSA12345', 'PPSA77777']}
    read(w, refresh=True)
    path = f"/admin/psn-accounts/{w['account']['id']}/games/register?console_id={cid}"
    apis = [admin_api('card328_race_a')[0], admin_api('card328_race_b')[0]]
    def register(api, title):
        return api.post(path, json={
            'code': 'PPSA77777',
            'title': title,
            'short_description': 'Corrida competitiva em alta velocidade.',
            'description': 'Simulador de corrida completo para teste de concorrência no cadastro.',
            'cover_url': 'https://img.example/race.png',
            'genres': ['Corrida'],
        }).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        codes = sorted(f.result(timeout=30) for f in [pool.submit(register, apis[0], 'Race One'), pool.submit(register, apis[1], 'Race Two')])
    assert codes == [201, 409]
    with tx() as conn:
        assert one(conn, "select count(*) n from game_launch_scripts where title_id='PPSA77777'")['n'] == 1


def test_card328_published_game_required_for_play(inventory_world):
    w = inventory_world
    with tx() as conn:
        conn.execute("update games set status='draft' where id=%s", (w['game']['id'],))
        conn.execute("update console_connection_configs set method='remote_play_native', network_route='internet_psn' where console_id=%s", (w['console']['id'],))
        conn.execute('update game_launch_scripts set detection_approved_at=%s where console_id=%s',
                     (timeutil.now(), w['console']['id']))
    read(w)
    with tx() as conn:
        service.require_game(conn, w['console']['id'], w['game']['id'], allow_pending=True)
        with pytest.raises(AppError) as exc:
            service.require_game(conn, w['console']['id'], w['game']['id'], for_play=True)
        assert exc.value.code == 'psapp_game_unpublished'


def test_card328_register_blocks_on_code_advisory_lock(inventory_world):
    """Prova a trava: sem o advisory lock do código, o cadastro não esperaria a transação que o detém."""
    import time
    w = inventory_world
    cid = _linkable_world(w)
    w['send'].return_value = {'result': 'success', 'codes': ['PPSA12345', 'PPSA77777']}
    read(w, refresh=True)
    def register():
        with tx() as conn:
            return service.register_installed_game(
                conn,
                w['p'],
                cid,
                'PPSA77777',
                title='Lock Game',
                short_description='Jogo de teste para concorrência.',
                description='Descrição completa do jogo usado no teste de trava transacional.',
                cover_url='https://img.example/lock.png',
                genres=['Ação'],
            )
    pool = ThreadPoolExecutor(max_workers=1)
    with tx() as holder:
        holder.execute('select pg_advisory_xact_lock(hashtextextended(%s,0))', (f'psapp-code:{cid}:PPSA77777',))
        future = pool.submit(register)
        time.sleep(1.5)
        assert not future.done()   # bloqueado pela trava do código
    assert future.result(timeout=15)['title'] == 'Lock Game'
    pool.shutdown()


@pytest.mark.parametrize('proactive', [False, True])
def test_card328_background_renewals_have_global_ceiling(inventory_world, monkeypatch, proactive):
    release, started = Event(), []
    def blocked(console_id, **kw):
        started.append(console_id)
        release.wait(10)
    monkeypatch.setattr(service, 'ensure_fresh', blocked)
    ids = [uuid4() for _ in range(6)]
    for console_id in ids:
        service.ensure_fresh_background(console_id, proactive=proactive)
    import time
    time.sleep(0.5)
    assert len(started) == 3   # teto global; as demais esperam o próximo ciclo
    release.set()
    time.sleep(0.5)
    service.ensure_fresh_background(ids[5], proactive=proactive)
    time.sleep(0.5)
    assert ids[5] in started


@pytest.fixture
def owner_draft_world(inventory_world):
    from test_owner import _owner
    w = inventory_world
    api, user = _owner('card328_draft_owner')
    with tx() as conn:   # fixture: troca de titular sem os triggers de imutabilidade (banco descartável)
        conn.execute("set local session_replication_role = replica")
        conn.execute('update consoles set owner_user_id=%s where id=%s', (user['id'], w['console']['id']))
        conn.execute('update ps5_console_selections set owner_user_id=%s where console_id=%s', (user['id'], w['console']['id']))
    w['send'].return_value = {'result': 'success', 'codes': ['PPSA12345', 'PPSA77777']}
    read(w, refresh=True)
    return w, api, user


def _drafts(user):
    with tx() as conn:
        return one(conn, 'select count(*) n from games where created_by=%s', (user['id'],))['n']


def test_card328_owner_suggests_game_with_installed_code_over_http(owner_draft_world):
    w, api, user = owner_draft_world
    path = f"/owner/consoles/{w['console']['id']}/game-drafts"
    # Código não instalado: 409 e nenhum rascunho órfão.
    bad = api.post(path, json={'title': 'Not installed', 'installed_code': 'PPSA99999'})
    assert bad.status_code == 409 and bad.json()['code'] == 'psapp_game_not_installed', bad.text
    assert _drafts(user) == 0
    # Código já mapeado a outro jogo: 409 e sem rascunho.
    mapped = api.post(path, json={'title': 'Dup', 'installed_code': 'PPSA12345'})
    assert mapped.status_code == 409 and mapped.json()['code'] == 'psapp_code_mapped', mapped.text
    assert _drafts(user) == 0
    # Sucesso (código com sufixo de edição é normalizado): rascunho + roteiro sem detecção aprovada.
    ok = api.post(path, json={'title': 'FIFA 27', 'installed_code': 'ppsa77777'})
    assert ok.status_code == 201, ok.text
    with tx() as conn:
        row = one(conn, 'select title_id, detection_approved_at from game_launch_scripts where game_id=%s', (ok.json()['id'],))
        assert row == {'title_id': 'PPSA77777', 'detection_approved_at': None}
        assert one(conn, 'select status from games where id=%s', (ok.json()['id'],))['status'] == 'draft'


def test_card328_owner_cannot_suggest_on_foreign_console(owner_draft_world):
    from test_owner import _owner
    w, _, _ = owner_draft_world
    other, other_user = _owner('card328_other_owner')
    response = other.post(f"/owner/consoles/{w['console']['id']}/game-drafts",
                          json={'title': 'Invasor', 'installed_code': 'PPSA77777'})
    assert response.status_code == 404
    assert _drafts(other_user) == 0


def test_card332_unknown_code_shows_name_already_detected_elsewhere(inventory_world):
    w = inventory_world
    with tx() as conn:
        removed = insert(conn, 'games', {'title': 'Removed', 'slug': 'removed', 'status': 'published',
                                         'deleted_at': timeutil.now()})
        insert(conn, 'game_launch_scripts', {'console_id': w['console']['id'], 'game_id': removed['id'],
            'title_id': 'PPSA99999', 'title_name': 'Jogo Detectado', 'detected_by': w['p'].user_id,
            'detection_approved_at': timeutil.now()})
        unapproved = insert(conn, 'games', {'title': 'Unapproved', 'slug': 'unapproved', 'status': 'published',
                                            'deleted_at': timeutil.now()})
        insert(conn, 'game_launch_scripts', {'console_id': w['console']['id'], 'game_id': unapproved['id'],
            'title_id': 'PPSA88888', 'title_name': 'Texto livre', 'detected_by': w['p'].user_id})
    w['send'].return_value = {'result': 'success', 'codes': ['PPSA99999', 'PPSA88888']}
    assert read(w)['pending'] == [{'code': 'PPSA88888', 'reason': 'unknown'},
                                  {'code': 'PPSA99999', 'reason': 'unknown', 'name': 'Jogo Detectado'}]


def test_card346_deleted_console_scripts_do_not_leak_to_recreated_console(inventory_world):
    """Card #346 (B): roteiros de consoles excluídos não vazam para _catalog() nem para name_unknown()."""
    w = inventory_world
    with tx() as conn:
        plat = one(conn, "select id from platforms where code='PS5'")['id']
        # Console excluído com roteiro aprovado de jogo publicado (w['game']) e de jogo desconhecido (PPSA99991).
        deleted_console = insert(conn, 'consoles', {
            'code': 'PS5-DEL-346', 'name': 'PS5 Excluido', 'platform_id': plat, 'deleted_at': timeutil.now(),
        })
        published_only_deleted = insert(conn, 'games', {
            'title': 'Gran Turismo Excluido', 'slug': 'gt-excluido-346', 'status': 'published',
        })
        insert(conn, 'game_platforms', {'game_id': published_only_deleted['id'], 'platform_id': plat})
        insert(conn, 'game_launch_scripts', {
            'console_id': deleted_console['id'], 'game_id': published_only_deleted['id'],
            'title_id': 'PPSA70001', 'title_name': 'GT Excluido',
            'detected_by': w['p'].user_id, 'detection_approved_at': timeutil.now(),
        })
        removed_game = insert(conn, 'games', {
            'title': 'Removido 346', 'slug': 'rem-346', 'status': 'published', 'deleted_at': timeutil.now(),
        })
        insert(conn, 'game_launch_scripts', {
            'console_id': deleted_console['id'], 'game_id': removed_game['id'],
            'title_id': 'PPSA70002', 'title_name': 'Nome do Console Excluido',
            'detected_by': w['p'].user_id, 'detection_approved_at': timeutil.now(),
        })

        # Console ativo paralelo com roteiro aprovado (deve continuar sendo reconhecido).
        active_peer = insert(conn, 'consoles', {
            'code': 'PS5-ACT-346', 'name': 'PS5 Ativo Peer', 'platform_id': plat,
        })
        published_active = insert(conn, 'games', {
            'title': 'Astro Bot Ativo', 'slug': 'astro-ativo-346', 'status': 'published',
        })
        insert(conn, 'game_platforms', {'game_id': published_active['id'], 'platform_id': plat})
        insert(conn, 'game_launch_scripts', {
            'console_id': active_peer['id'], 'game_id': published_active['id'],
            'title_id': 'PPSA70003', 'title_name': 'Astro Bot Peer',
            'detected_by': w['p'].user_id, 'detection_approved_at': timeutil.now(),
        })

        # Novo console recém-recriado (sem roteiros próprios).
        recreated = insert(conn, 'consoles', {
            'code': 'PS5-NEW-346', 'name': 'PS5 Recriado', 'platform_id': plat,
        })

        catalog_codes = {row['title_id'] for row in service._catalog(conn, recreated['id'])}
        assert 'PPSA70001' not in catalog_codes
        assert 'PPSA70003' in catalog_codes

        named = service.name_unknown(conn, [
            {'code': 'PPSA70002', 'reason': 'unknown'},
            {'code': 'PPSA70003', 'reason': 'unknown'},
        ])
        assert named == [
            {'code': 'PPSA70002', 'reason': 'unknown'},
            {'code': 'PPSA70003', 'reason': 'unknown', 'name': 'Astro Bot Peer'},
        ]


def _detect_payload(monkeypatch, console_id, game_id):
    """Payload enviado ao agente no Reconhecer jogo; nenhum agente real."""
    from app.routers import launch_scripts as router
    sent = []
    agent = Mock(script_test=lambda ref, data: sent.append(data) or {})
    monkeypatch.setattr(router, '_agent', lambda *a: (agent, None))
    monkeypatch.setattr(router, 'guard_profile', lambda *a: 0)
    router._detect(console_id, game_id, None)
    return sent[0]


@pytest.mark.parametrize('case,wanted', [
    ('own_deleted_console', 'PPSA77777'),
    ('published_on_active_console', 'PPSA77777'),
    ('code_not_installed', None),
    ('other_owner', None),
    ('not_approved', None),
    ('code_of_another_game', None),
])
def test_card520_detect_uses_known_installed_code_before_screen(owner_draft_world, monkeypatch, case, wanted):
    w, _, user = owner_draft_world
    cid = w['console']['id']
    active_peer = case == 'published_on_active_console'
    with tx() as conn:
        platform = one(conn, 'select platform_id from consoles where id=%s', (cid,))['platform_id']
        owner = make_user('card520_other')['id'] if case == 'other_owner' else user['id']
        source = insert(conn, 'consoles', {'code': 'PS5-520', 'name': 'Cadastro anterior', 'platform_id': platform,
            'owner_user_id': owner, 'deleted_at': None if active_peer else timeutil.now()})
        game = insert(conn, 'games', {'title': 'Jogo 520', 'slug': 'jogo-520', 'created_by': owner,
            'status': 'published' if active_peer else 'draft'})
        insert(conn, 'game_platforms', {'game_id': game['id'], 'platform_id': platform})
        code = 'PPSA55555' if case == 'code_not_installed' else 'PPSA77777'
        if case == 'code_of_another_game':
            code = 'PPSA12345'   # já mapeado a outro jogo no roteiro do próprio console
        insert(conn, 'game_launch_scripts', {'console_id': source['id'], 'game_id': game['id'], 'title_id': code,
            'detection_approved_at': None if case == 'not_approved' else timeutil.now()})
        insert(conn, 'console_game_assignments', {'console_id': cid, 'game_id': game['id'], 'status': 'active',
            'starts_at': timeutil.now(), 'ends_at': timeutil.now() + timedelta(hours=2)})
    payload = _detect_payload(monkeypatch, cid, game['id'])
    assert payload.get('title_id') == wanted
    assert payload['detect'] is True
    with tx() as conn:   # só pista: nada é copiado nem aprovado no console novo
        assert not one(conn, 'select 1 from game_launch_scripts where console_id=%s and game_id=%s', (cid, game['id']))
