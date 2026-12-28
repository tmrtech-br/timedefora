"""Card 569: tela "Agora" do painel (só leitura)."""
import json
from datetime import timedelta

from psycopg.types.json import Jsonb

from app.core import timeutil
from app.core.db import insert, tx
from conftest import admin_api, at, login, make_user, pay, reserve

SECRET = 'token=abc123segredo postgresql://u:s@h/db ocupado'


def _reservation(world, freeze):
    freeze(at(2, 8))
    player = login(make_user('maria_agora'))
    rid = reserve(player, world, 10, 'scheduled', at(2, 8, 10)).json()['id']
    assert pay(player, rid).status_code == 200
    freeze(at(2, 8, 5))
    return rid


def _staff(username, role='superadmin', **overrides):
    api, user = admin_api(username=username, role=role)
    if overrides:
        with tx() as conn:
            insert(conn, 'user_permissions', {'user_id': user['id'], 'overrides': Jsonb(overrides)})
    return api


def _card(api):
    response = api.get('/admin/console-now')
    assert response.status_code == 200, response.text
    return response.json(), response.json()['consoles'][0]


def _prep(conn, rid, world, **extra):
    conn.execute('delete from console_preparations where reservation_id=%s', (rid,))
    return insert(conn, 'console_preparations', dict(reservation_id=rid, console_id=world['console']['id'], **extra))


def test_preparo_com_recibo_e_cliente_mascarado(world, freeze):
    rid = _reservation(world, freeze)
    with tx() as conn:
        prep = _prep(conn, rid, world, attempts=2)
        conn.execute('''insert into preparation_cleanup_receipts(preparation_id,reservation_id,console_id,attempt,
            dispatch_agent_id,unleased_confirmed_at) values (%s,%s,%s,1,%s,clock_timestamp())''',
                     (prep['id'], rid, world['console']['id'], world['agent']['id']))
        conn.execute('''insert into preparation_cleanup_receipts(preparation_id,reservation_id,console_id,attempt)
            values (%s,%s,%s,2)''', (prep['id'], rid, world['console']['id']))
    body, card = _card(_staff('chefe'))
    assert card['state'] == 'preparando' and body['sessions_visible'] is True
    assert card['preparation']['attempts'] == 2
    assert card['preparation']['client'] == 'ma••••a'
    assert [r['status'] for r in card['preparation']['receipts']] == ['confirmada', 'aguardando']
    assert 'maria_agora' not in json.dumps(body)


def test_falha_com_passo_a_passo_sem_texto_bruto_e_janela_de_24h(world, freeze):
    rid = _reservation(world, freeze)
    with tx() as conn:
        incident = insert(conn, 'service_incidents', {'console_id': world['console']['id'], 'reservation_id': rid,
                                                      'kind': 'console_failure', 'description': f'maria_agora {SECRET}',
                                                      'started_at': timeutil.now()})
        _prep(conn, rid, world, attempts=3, status='failed', failed_at=timeutil.now(), last_message=SECRET,
              incident_id=incident['id'])
        conn.execute("update reservations set status='needs_resolution' where id=%s", (rid,))
    api = _staff('chefe')
    body, card = _card(api)
    failure = card['failure']
    assert failure['code'] == 'console_ocupado' and failure['open'] is True
    assert failure['attempts'] == 3 and failure['reservation_code'] and failure['steps'] and failure['tried']
    text = json.dumps(body, ensure_ascii=False)
    assert 'segredo' not in text and 'postgresql' not in text and 'maria_agora' not in text

    with tx() as conn:
        conn.execute('update service_incidents set resolved_at=%s where id=%s', (timeutil.now(), incident['id']))
    assert _card(api)[1]['failure']['open'] is False
    freeze(timeutil.now() + timedelta(hours=25))
    assert _card(_staff('outro_chefe'))[1]['failure'] is None


def test_permissoes_e_sem_dinheiro(world, freeze):
    rid = _reservation(world, freeze)
    with tx() as conn:
        _prep(conn, rid, world, attempts=1, status='failed', failed_at=timeutil.now(), last_message='perfil')
    api = _staff('operador_agora', 'operator', **{'menu:sessoes': False, 'menu:financeiro': False})
    body, card = _card(api)
    assert body['sessions_visible'] is False
    assert card['session'] is None and card['preparation'] is None
    assert card['failure']['code'] == 'perfil'
    assert card['failure']['reservation_code'] is None and card['failure']['game'] is None
    text = json.dumps(body, ensure_ascii=False)
    assert '_cents' not in text and 'R$' not in text and 'ma••••a' not in text
    blocked = _staff('operador_sem_consoles', 'operator', **{'menu:consoles': False})
    assert blocked.get('/admin/console-now').status_code == 403
    client = login(make_user('cliente_agora'))
    assert client.get('/admin/console-now').status_code == 403


def test_offline_quando_o_agente_para(world, freeze):
    freeze(at(2, 8))
    with tx() as conn:
        conn.execute("update console_agents set status='offline', last_heartbeat_at=%s where id=%s",
                     (timeutil.now() - timedelta(minutes=10), world['agent']['id']))
    card = _card(_staff('chefe'))[1]
    assert card['state'] == 'offline'
    assert card['failure']['code'] == 'agente_offline' and card['failure']['open'] is True
