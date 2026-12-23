"""Card 501: avisos em popup para admin e superadmin (GET /admin/popup-alerts)."""
from datetime import timedelta
from urllib.parse import quote
from uuid import uuid4

from psycopg.types.json import Jsonb

from app.core import timeutil
from app.core.db import insert, one, tx
from tests.conftest import Api, add_pix, admin_api, at, login, make_user, pay, reserve
from test_owner_game_edits import editing, proposal  # noqa: F401 (fixture)

URL = '/admin/popup-alerts'


def _feed(api, since):
    response = api.get(f'{URL}?since={quote(since.isoformat())}')
    assert response.status_code == 200, response.text
    return response.json()


def _events(world, at):
    """Incidente, console novo enviado para análise e alteração de jogo enviada."""
    console_id = world['console']['id']
    owner = make_user('dono_popup', roles=('client', 'owner'))
    with tx() as conn:
        incident = insert(conn, 'service_incidents', {'console_id': console_id, 'kind': 'agent_offline',
                                                      'description': 'x', 'created_at': at})
        conn.execute("""update consoles set owner_user_id=%s, owner_review_status='submitted', owner_submitted_at=%s
                        where id=%s""", (owner['id'], at, console_id))
        revision = insert(conn, 'owner_game_revisions', {
            'game_id': world['game']['id'], 'console_id': console_id, 'owner_user_id': owner['id'], 'revision_id': uuid4(),
            'status': 'pending', 'before_data': Jsonb({}), 'after_data': Jsonb({}), 'submitted_at': at})
    return incident, revision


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


def test_tres_tipos_com_texto_link_e_cursor(world):
    before = timeutil.now()
    incident, revision = _events(world, before + timedelta(seconds=1))
    api, _ = admin_api('adm_popup', 'admin')
    timeutil.set_now(before + timedelta(seconds=30))
    items = {i['kind']: i for i in _feed(api, before)['items']}
    assert set(items) == {'incident', 'console', 'game'}
    assert items['incident']['id'] == f"incident:{incident['id']}"
    assert items['incident']['text'].startswith('Agente desconectado em ')
    assert items['incident']['link'] == f"/admin/sessoes?incidente={incident['id']}#incidentes"
    assert items['console']['link'] == f"/admin/aprovacoes?console={world['console']['id']}"
    assert items['game']['link'] == f"/admin/aprovacoes?jogo={world['game']['id']}"
    assert items['game']['id'].startswith(f"game:{revision['id']}:")
    # Passada a folga de 2 minutos, o cursor não traz de novo.
    timeutil.set_now(before + timedelta(minutes=10))
    assert _feed(api, before + timedelta(minutes=5))['items'] == []


def test_reserva_nao_gera_aviso(world):
    before = timeutil.now()
    freeze_at = at(2, 7, 30)
    timeutil.set_now(freeze_at)
    player = login(make_user('jogador_popup'))
    booking = reserve(player, world, 30)
    assert booking.status_code == 201, booking.text
    api, _ = admin_api('adm_popup', 'admin')
    assert _feed(api, before)['items'] == []
    pay(player, booking.json()['id'])
    assert _feed(api, before)['items'] == []


def test_jogo_novo_em_console_aprovado_so_avisa_quando_o_dono_envia(world):
    before = timeutil.now()
    sent = before + timedelta(seconds=1)
    owner = make_user('dono_popup', roles=('client', 'owner'))
    console_id = world['console']['id']
    with tx() as conn:
        # O proprietário adicionou o período, mas ainda não apertou "Enviar alterações para análise".
        conn.execute("""update consoles set owner_user_id=%s, owner_review_status='changes_pending', owner_approved_at=%s,
                        owner_submitted_at=%s where id=%s""", (owner['id'], before, before - timedelta(days=9), console_id))
        conn.execute("update console_game_assignments set status='pending_review' where id=%s", (world['assignment']['id'],))
    api, _ = admin_api('adm_popup', 'admin')
    assert _feed(api, before)['items'] == []
    with tx() as conn:
        conn.execute("update consoles set owner_review_status='submitted', owner_submitted_at=%s where id=%s",
                     (sent, console_id))
    timeutil.set_now(before + timedelta(seconds=30))
    items = _feed(api, before)['items']
    assert [i['kind'] for i in items] == ['game']   # um aviso só: não repete como "console"
    assert items[0]['text'].startswith('GTA VI em ')
    assert items[0]['link'] == f'/admin/aprovacoes?aba=games&console={console_id}'


def test_editar_de_novo_uma_alteracao_pendente_nao_avisa_outra_vez(editing):
    owner_api, _, path = editing
    before = timeutil.now()
    timeutil.set_now(before + timedelta(seconds=1))
    assert owner_api.patch(path, json=proposal()).status_code == 200
    api, _ = admin_api('adm_popup', 'admin')
    first = [i['id'] for i in _feed(api, before)['items']]
    assert len(first) == 1
    timeutil.set_now(before + timedelta(minutes=1))
    assert owner_api.patch(path, json=proposal(description='Outra revisão')).status_code == 200
    assert [i['id'] for i in _feed(api, before)['items']] == first


def test_reenviar_deteccao_nao_repete_o_jogo_ja_avisado(editing, world):
    owner_api, _, _ = editing
    before = timeutil.now()
    console_id = world['console']['id']
    with tx() as conn:
        insert(conn, 'game_launch_scripts', {'console_id': console_id, 'game_id': world['game']['id'], 'title_id': 'PPSA12345', 'detected_at': timeutil.now()})
    with tx() as conn:   # card 504: enviar o reconhecimento exige a chave Pix do proprietário
        add_pix(conn, one(conn, 'select owner_user_id from consoles where id=%s', (console_id,))['owner_user_id'])
    submit = f'/owner/consoles/{console_id}/launch-scripts/submit'
    timeutil.set_now(before + timedelta(seconds=1))
    assert owner_api.post(submit).status_code == 200
    api, _ = admin_api('adm_popup', 'admin')
    items = _feed(api, before)['items']
    assert [i['link'] for i in items] == [f'/admin/aprovacoes?reconhecimento={console_id}']
    first = [i['id'] for i in items]
    timeutil.set_now(before + timedelta(minutes=1))
    assert owner_api.post(submit).status_code == 200
    assert [i['id'] for i in _feed(api, before)['items']] == first


def test_menu_bloqueado_nao_recebe_aquele_tipo(world):
    before = timeutil.now()
    _events(world, before + timedelta(seconds=1))
    api, user = admin_api('adm_popup', 'admin')
    with tx() as conn:
        conn.execute('insert into user_permissions(user_id, overrides) values (%s,%s)',
                     (user['id'], Jsonb({'menu:sessoes': False})))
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
