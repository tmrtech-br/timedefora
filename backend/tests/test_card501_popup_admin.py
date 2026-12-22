"""Card 501: avisos em popup para admin e superadmin (GET /admin/popup-alerts)."""
from datetime import timedelta
from urllib.parse import quote
from uuid import uuid4

from psycopg.types.json import Jsonb

from app.core import timeutil
from app.core.db import insert, one, tx
from tests.conftest import Api, admin_api, login, make_user

URL = '/admin/popup-alerts'


def _feed(api, since):
    response = api.get(f'{URL}?since={quote(since.isoformat())}')
    assert response.status_code == 200, response.text
    return response.json()


def _events(world, at):
    """Um evento de cada tipo, como o sistema grava."""
    console_id = world['console']['id']
    owner = make_user('dono_popup', roles=('client', 'owner'))
    player = make_user('jogador_popup')
    with tx() as conn:
        game_id = world['game']['id']
        incident = insert(conn, 'service_incidents', {'console_id': console_id, 'kind': 'agent_offline',
                                                      'description': 'x', 'created_at': at})
        reservation = insert(conn, 'reservations', {
            'code': 'POPUP1', 'user_id': player['id'], 'game_id': game_id, 'console_id': console_id, 'mode': 'scheduled',
            'assignment_id': world['assignment']['id'], 'package_id': one(conn, 'select id from price_packages limit 1')['id'],
            'minutes': 30, 'setup_minutes': 2, 'starts_at': at + timedelta(days=1), 'ends_at': at + timedelta(days=1, minutes=30),
            'blocked_until': at + timedelta(days=1, minutes=32), 'status': 'pending_payment', 'price_cents': 1000,
            'discount_cents': 0, 'total_cents': 1000, 'created_at': at})
        conn.execute("""update consoles set owner_user_id=%s, owner_review_status='submitted', owner_submitted_at=%s
                        where id=%s""", (owner['id'], at, console_id))
        revision = uuid4()
        conn.execute("""insert into owner_game_revisions(game_id, console_id, owner_user_id, revision_id, status,
                        before_data, after_data, submitted_at) values (%s,%s,%s,%s,'pending',%s,%s,%s)""",
                     (game_id, console_id, owner['id'], revision, Jsonb({}), Jsonb({}), at))
    return incident, reservation, revision


def test_so_admin_e_superadmin_veem(world):
    assert Api().get(URL).status_code == 401
    assert login(make_user('cli_popup')).get(URL).status_code == 403
    operator, _ = admin_api('op_popup', 'operator')
    assert operator.get(URL).status_code == 403
    for name, role in (('adm_popup', 'admin'), ('super_popup', 'superadmin')):
        api, _ = admin_api(name, role)
        assert api.get(URL).status_code == 200


def test_primeira_consulta_nao_despeja_historico(world):
    _events(world, timeutil.now())
    api, _ = admin_api('adm_popup', 'admin')
    body = api.get(URL).json()
    assert body['items'] == [] and body['now'] and body['sticky'] is False


def test_quatro_tipos_com_texto_link_e_cursor(world):
    before = timeutil.now()
    incident, reservation, revision = _events(world, before + timedelta(seconds=1))
    api, _ = admin_api('adm_popup', 'admin')
    timeutil.set_now(before + timedelta(seconds=30))
    items = {i['kind']: i for i in _feed(api, before)['items']}
    assert set(items) == {'incident', 'reservation', 'console', 'game'}
    assert items['incident']['id'] == f"incident:{incident['id']}"
    assert items['incident']['text'].startswith('Agente desconectado em ')
    assert items['incident']['link'] == '/admin/sessoes'
    assert items['reservation']['id'] == f"reservation:{reservation['id']}"
    assert items['reservation']['link'] == '/admin/reservas'
    assert items['console']['link'] == items['game']['link'] == '/admin/aprovacoes'
    assert items['game']['id'] == f'game:{revision}'
    # Passada a folga de 2 minutos, o cursor não traz de novo.
    timeutil.set_now(before + timedelta(minutes=10))
    assert _feed(api, before + timedelta(minutes=5))['items'] == []


def test_jogo_novo_em_console_aprovado_vira_um_aviso_por_jogo(world):
    before = timeutil.now()
    with tx() as conn:
        window = one(conn, 'select id from console_game_assignments limit 1')
        conn.execute("update console_game_assignments set status='pending_review', created_at=%s where id=%s",
                     (before + timedelta(seconds=1), window['id']))
    api, _ = admin_api('adm_popup', 'admin')
    items = _feed(api, before)['items']
    assert [i['kind'] for i in items] == ['game']
    assert items[0]['link'] == '/admin/aprovacoes'


def test_menu_bloqueado_nao_recebe_aquele_tipo(world):
    before = timeutil.now()
    _events(world, before + timedelta(seconds=1))
    api, user = admin_api('adm_popup', 'admin')
    with tx() as conn:
        conn.execute('insert into user_permissions(user_id, overrides) values (%s,%s)',
                     (user['id'], Jsonb({'menu:sessoes': False, 'menu:reservas': False})))
    assert {i['kind'] for i in _feed(api, before)['items']} == {'console', 'game'}


def test_cursor_antigo_fica_limitado_a_um_dia_e_a_vinte_avisos(world):
    now = timeutil.now()
    with tx() as conn:
        for n in range(25):
            insert(conn, 'service_incidents', {'kind': 'other', 'description': 'x', 'created_at': now - timedelta(minutes=n)})
        old = insert(conn, 'service_incidents', {'kind': 'other', 'description': 'x', 'created_at': now - timedelta(days=3)})
    api, _ = admin_api('adm_popup', 'admin')
    items = _feed(api, now - timedelta(days=30))['items']
    assert len(items) == 20
    assert f"incident:{old['id']}" not in {i['id'] for i in items}
    assert [i['at'] for i in items] == sorted(i['at'] for i in items)


def test_parametro_padrao_desligado_e_somente_admin_altera(world):
    api, _ = admin_api('adm_popup', 'admin')
    assert api.get('/admin/settings').json()['values']['admin_popup_sticky'] is False
    operator, _ = admin_api('op_popup', 'operator')
    assert operator.put('/admin/settings/admin_popup_sticky', json={'value': True, 'reason': 'teste'}).status_code == 403
    assert api.put('/admin/settings/admin_popup_sticky', json={'value': 'sim', 'reason': 'teste'}).status_code == 422
    assert api.put('/admin/settings/admin_popup_sticky', json={'value': True, 'reason': 'teste'}).status_code == 200
    assert api.get(URL).json()['sticky'] is True
