"""Excluir proprietário (superadmin e Perfil) retira os consoles junto; pendências bloqueiam e são listadas."""
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from uuid import uuid4

import pytest

from app.core import timeutil
from app.core.db import all_, insert, one, tx
from app.services import scheduling, spectator_consoles
from conftest import add_pix, admin_api, at, login, make_user

PATHS = ('superadmin', 'perfil')


@pytest.fixture
def owned(world):
    """Proprietário com o console do cenário publicado, um vínculo pendente, janela e tarifa."""
    owner = make_user('dono_excluir', roles=('client', 'owner'))
    cid = world['console']['id']
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=%s where id=%s', (owner['id'], cid))
        conn.execute("insert into console_operating_hours(console_id,weekday,opens_at,closes_at) values (%s,3,'08:00','10:00')", (cid,))
        insert(conn, 'owner_console_rates', {'console_id': cid, 'min_minutes': 10, 'max_minutes': 120, 'rate_cents': 100, 'rate_unit': 'hour'})
        insert(conn, 'console_game_assignments', {'console_id': cid, 'game_id': world['game']['id'],
            'starts_at': at(3, 8), 'ends_at': at(3, 10), 'status': 'pending_review'})
    return {**world, 'owner': owner, 'cid': cid}


def delete(path, owned):
    owner = owned['owner']
    if path == 'superadmin':
        admin, _ = admin_api('chefe_' + uuid4().hex[:6])
        return admin.delete(f"/admin/users/{owner['id']}")
    return login(owner).post('/me/deletion', json={'current_password': owner['password'], 'confirmed': True,
                                                  'idempotency_key': str(uuid4())})


def reservation(owned, status='confirmed', *, owner=True, console_id=None):
    player = make_user('jog_' + uuid4().hex[:8])
    with tx() as conn:
        return insert(conn, 'reservations', {'code': 'R' + uuid4().hex[:8].upper(), 'user_id': player['id'],
            'game_id': owned['game']['id'], 'console_id': console_id or owned['cid'],
            'assignment_id': owned['assignment']['id'], 'mode': 'scheduled', 'minutes': 10,
            'starts_at': at(2, 8), 'ends_at': at(2, 8, 10), 'blocked_until': at(2, 8, 10), 'status': status,
            'price_cents': 100, 'total_cents': 100, 'owner_user_id': owned['owner']['id'] if owner else None,
            'owner_share_bps': 5000 if owner else None})


def untouched(owned):
    with tx() as conn:
        u = one(conn, 'select deleted_at from users where id=%s', (owned['owner']['id'],))
        consoles = all_(conn, 'select deleted_at, is_published from consoles where owner_user_id=%s', (owned['owner']['id'],))
    assert u['deleted_at'] is None
    assert consoles and all(c['deleted_at'] is None and c['is_published'] for c in consoles)


def blocked(response, code):
    assert response.status_code == 409, response.text
    found = [b for b in response.json()['impediments'] if b['code'] == code]
    assert found, response.json()
    return found[0]


@pytest.mark.parametrize('path', PATHS)
def test_01_sessao_ativa_bloqueia_e_lista(owned, path):
    r = reservation(owned, 'active')
    with tx() as conn:
        insert(conn, 'game_sessions', {'reservation_id': r['id'], 'user_id': r['user_id'], 'console_id': r['console_id'],
            'status': 'active', 'adapter_method': 'simulated', 'contract_starts_at': r['starts_at'],
            'contract_ends_at': r['ends_at']})
    item = blocked(delete(path, owned), 'sessions')['items'][0]
    assert (item['console'], item['code'], item['status']) == ('PS5 nº 01', r['code'], 'active')
    assert item['starts_at']
    untouched(owned)


@pytest.mark.parametrize('path', PATHS)
def test_02_reserva_paga_futura_bloqueia_sem_cancelar_nem_reembolsar(owned, path):
    r = reservation(owned)
    with tx() as conn:
        insert(conn, 'payments', {'reservation_id': r['id'], 'user_id': r['user_id'], 'provider': 'simulated',
            'status': 'approved', 'amount_cents': 100, 'idempotency_key': str(uuid4())})
    item = blocked(delete(path, owned), 'reservations')['items'][0]
    assert (item['console'], item['code'], item['status']) == ('PS5 nº 01', r['code'], 'confirmed')
    assert item['starts_at'].startswith('2026-12-02')
    untouched(owned)
    with tx() as conn:
        assert one(conn, 'select status from reservations where id=%s', (r['id'],))['status'] == 'confirmed'
        assert not one(conn, 'select 1 from refunds')


@pytest.mark.parametrize('status,owner', [('pending_payment', True), ('needs_resolution', True), ('confirmed', False)])
def test_03_reserva_no_console_do_dono_bloqueia(owned, status, owner):
    """owner=False: reserva feita antes de o console passar ao proprietário."""
    r = reservation(owned, status, owner=owner)
    assert blocked(delete('superadmin', owned), 'reservations')['items'][0]['code'] == r['code']
    untouched(owned)


@pytest.mark.parametrize('path', PATHS)
def test_04_repasse_nao_pago_bloqueia_e_mantem_pix(owned, path):
    r = reservation(owned, 'completed')
    with tx() as conn:
        add_pix(conn, owned['owner']['id'])
        s = insert(conn, 'game_sessions', {'reservation_id': r['id'], 'user_id': r['user_id'], 'console_id': r['console_id'],
            'status': 'ended', 'adapter_method': 'simulated', 'contract_starts_at': r['starts_at'],
            'contract_ends_at': r['ends_at']})
        st = insert(conn, 'owner_settlements', {'session_id': s['id'], 'reservation_id': r['id'],
            'owner_user_id': owned['owner']['id'], 'base_cents': 100, 'owner_share_bps': 5000, 'owner_cents': 50,
            'status': 'paid'})
        insert(conn, 'owner_payouts', {'settlement_id': st['id'], 'owner_user_id': owned['owner']['id'],
            'amount_cents': 50, 'status': 'scheduled', 'scheduled_for': timeutil.now()})
    blocked(delete(path, owned), 'payouts')
    untouched(owned)
    with tx() as conn:
        assert one(conn, 'select 1 from owner_payout_destinations where user_id=%s', (owned['owner']['id'],))


@pytest.mark.parametrize('path', PATHS)
def test_05_sem_pendencias_retira_console_e_publicacao(owned, path):
    response = delete(path, owned)
    assert response.status_code in (200, 202), response.text
    with tx() as conn:
        c = one(conn, 'select deleted_at, is_published, status from consoles where id=%s', (owned['cid'],))
        assert c['deleted_at'] and not c['is_published'] and c['status'] == 'disabled'
        assert {a['status'] for a in all_(conn, 'select status from console_game_assignments where console_id=%s',
                                          (owned['cid'],))} == {'archived'}
        assert one(conn, 'select method from console_connection_configs where console_id=%s', (owned['cid'],))['method'] == 'unconfigured'
        assert not scheduling.eligible_consoles(conn, owned['game']['id'])
        assert one(conn, "select 1 from audit_logs where action='console.deleted' and record_id=%s", (str(owned['cid']),))
        roles = one(conn, 'select count(*) n from role_assignments where user_id=%s and revoked_at is null', (owned['owner']['id'],))
        u = one(conn, 'select email from users where id=%s', (owned['owner']['id'],))
    assert roles['n'] == 0
    # Decisão do dono: só o Perfil anonimiza.
    assert (u['email'] == owned['owner']['email']) is (path == 'superadmin')


def _second_console(owned):
    with tx() as conn:
        c = insert(conn, 'consoles', {'code': 'PS5-02', 'name': 'PS5 nº 02', 'platform_id': owned['platform']['id'],
            'status': 'online', 'agent_id': owned['agent']['id'], 'owner_user_id': owned['owner']['id']})
        insert(conn, 'console_connection_configs', {'console_id': c['id'], 'method': 'unconfigured', 'agent_id': owned['agent']['id']})
    return c


@pytest.mark.parametrize('path', PATHS)
def test_06_dois_consoles_um_com_reserva_nenhum_e_retirado(owned, path):
    second = _second_console(owned)
    reservation(owned, console_id=second['id'])
    assert blocked(delete(path, owned), 'reservations')['items'][0]['console'] == 'PS5 nº 02'
    with tx() as conn:
        assert one(conn, 'select count(*) n from consoles where owner_user_id=%s and deleted_at is null',
                   (owned['owner']['id'],))['n'] == 2


@pytest.mark.parametrize('path', PATHS)
def test_07_falha_no_meio_desfaz_tudo(owned, path, monkeypatch):
    _second_console(owned)
    original, calls = spectator_consoles.prune_deleted, []

    def fail_second(conn):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError('falha no segundo console')
        original(conn)

    monkeypatch.setattr(spectator_consoles, 'prune_deleted', fail_second)
    with pytest.raises(RuntimeError):
        delete(path, owned)
    with tx() as conn:
        assert one(conn, 'select deleted_at from users where id=%s', (owned['owner']['id'],))['deleted_at'] is None
        assert one(conn, 'select count(*) n from consoles where owner_user_id=%s and deleted_at is null',
                   (owned['owner']['id'],))['n'] == 2


def test_08_reserva_criada_durante_a_exclusao_e_respeitada(owned):
    admin, _ = admin_api()
    player = make_user('jog_corrida')
    with ThreadPoolExecutor(1) as pool:
        with tx() as conn:  # transação normal em andamento, como a criação de uma reserva
            insert(conn, 'reservations', {'code': 'RCORRIDA', 'user_id': player['id'], 'game_id': owned['game']['id'],
                'console_id': owned['cid'], 'assignment_id': owned['assignment']['id'], 'mode': 'scheduled', 'minutes': 10,
                'starts_at': at(2, 8), 'ends_at': at(2, 8, 10), 'blocked_until': at(2, 8, 10), 'status': 'confirmed',
                'price_cents': 100, 'total_cents': 100})
            future = pool.submit(admin.delete, f"/admin/users/{owned['owner']['id']}")
            with pytest.raises(FutureTimeout):
                future.result(timeout=2)
        response = future.result(timeout=30)
    blocked(response, 'reservations')
    untouched(owned)


@pytest.mark.parametrize('path', PATHS)
def test_09_historico_preservado(owned, path):
    r = reservation(owned, 'completed')
    with tx() as conn:
        p = insert(conn, 'payments', {'reservation_id': r['id'], 'user_id': r['user_id'], 'provider': 'simulated',
            'status': 'approved', 'amount_cents': 100, 'idempotency_key': str(uuid4())})
        before = one(conn, 'select count(*) n from audit_logs')['n']
    assert delete(path, owned).status_code in (200, 202)
    with tx() as conn:
        assert one(conn, 'select console_id, total_cents from reservations where id=%s', (r['id'],)) == {
            'console_id': owned['cid'], 'total_cents': 100}
        assert one(conn, 'select amount_cents from payments where id=%s', (p['id'],))['amount_cents'] == 100
        assert one(conn, 'select count(*) n from audit_logs')['n'] > before
        assert one(conn, 'select 1 from owner_console_rates where console_id=%s', (owned['cid'],))


@pytest.mark.parametrize('path', PATHS)
@pytest.mark.parametrize('kind,code', [('psn', 'psn'), ('pairing', 'pairings'), ('real', 'console_integrations')])
def test_10_psn_pareamento_e_conexao_real_continuam_bloqueando(owned, path, kind, code):
    with tx() as conn:
        if kind == 'psn':
            insert(conn, 'psn_accounts', {'agent_id': owned['agent']['id'], 'owner_user_id': owned['owner']['id'], 'label': 'Teste'})
        elif kind == 'pairing':
            insert(conn, 'remote_play_pairings', {'console_id': owned['cid']})
        else:
            conn.execute("update console_connection_configs set method='remote_play_direct' where console_id=%s", (owned['cid'],))
    blocked(delete(path, owned), code)
    with tx() as conn:
        assert one(conn, 'select deleted_at from consoles where id=%s', (owned['cid'],))['deleted_at'] is None


def _orphan(owned):
    """Órfão deixado pelo comportamento antigo: dono excluído, console ainda ativo."""
    with tx() as conn:
        conn.execute('update users set deleted_at=%s where id=%s', (timeutil.now(), owned['owner']['id']))
        conn.execute('update consoles set is_published=false where id=%s', (owned['cid'],))


def test_11_equipe_exclui_console_orfao(owned):
    _orphan(owned)
    admin, _ = admin_api()
    assert admin.delete(f"/admin/consoles/{owned['cid']}").status_code == 200


def test_12_console_orfao_nao_pode_ser_publicado(owned):
    _orphan(owned)
    admin, _ = admin_api()
    # Regra do #655: a equipe nunca publica console de proprietário, órfão ou não; ela só pode excluí-lo (test_11).
    for route in ('consoles', 'console-onboardings'):
        response = admin.post(f"/admin/{route}/{owned['cid']}/publish")
        assert response.status_code == 403, response.text
    with tx() as conn:
        assert one(conn, 'select is_published from consoles where id=%s', (owned['cid'],))['is_published'] is False


def test_lista_de_usuarios_informa_consoles_do_proprietario(owned):
    admin, _ = admin_api()
    rows = admin.get('/admin/users?q=dono_excluir').json()
    assert rows[0]['owned_consoles'] == ['PS5 nº 01']


def test_perfil_informa_consoles_mesmo_sem_pendencia(owned):
    body = login(owned['owner']).get('/me/deletion-eligibility').json()
    assert body['eligible'] is True, body
    assert body['owned_consoles'] == ['PS5 nº 01']
