"""Card 569: tela "Agora" do painel (só leitura)."""
import json
from datetime import timedelta

import pytest
from psycopg.types.json import Jsonb

from app.core import timeutil
from app.core.db import insert, tx
from app.services import console_now, console_reconnect, preparation
from conftest import Api, admin_api, at, login, make_user, pay, reserve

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


# --- Revisão do PR 847 -------------------------------------------------------------------------------------------

def _session(conn, rid, world, status='active'):
    r = conn.execute('select * from reservations where id=%s', (rid,)).fetchone()
    conn.execute("update reservations set status='active' where id=%s", (rid,))
    return insert(conn, 'game_sessions', {'reservation_id': rid, 'user_id': r['user_id'], 'console_id': world['console']['id'],
                                          'status': status, 'adapter_method': 'simulated', 'contract_starts_at': at(2, 8, 10),
                                          'contract_ends_at': at(2, 8, 20)})


PREP_CASES = [
    ('limpeza_pendente', preparation.CLEANUP_BLOCKED),
    ('perfil', 'Perfil divergente ou inconclusivo.'),
    ('tela_inicial', 'Tela inicial não reconhecida'),
    ('psn_nao_encontrou', 'A PSN não encontrou o console'),
    ('console_ocupado', 'O console pode estar ocupado'),
    ('abertura_suspensa', preparation.CLOUD_PAUSED),
    ('abertura_recusada', 'Abertura cloud falhou após 3 recusas repetidas (perfil).'),
    ('prazo_esgotado', 'Prazo de preparação esgotado antes de o console ficar pronto.'),
    ('vinculo_psapp', 'Vínculo do PlayStation App incompleto neste PS5.'),
    ('codigo_divergente', 'Código do jogo divergente; liberação bloqueada para revisão.'),
    ('manutencao_programada', 'A manutenção impediu a preparação do console.'),
    ('agente_incompativel', 'ConsoleAgent sem recibo de limpeza compatível; procure o suporte.'),
    ('agente_offline', 'Não foi possível falar com o computador que controla o console.'),
    ('console_sem_resposta', 'O console demorou para responder (pode estar reconectando).'),
    ('preparo_nao_concluido', 'erro qualquer'),
]
INCIDENT_CASES = [
    ('transmissao', 'stream_failure', False, 'Falha ao iniciar stream: x'),
    ('jogo_errado', 'stream_failure', False, console_reconnect.WRONG_GAME_REASON),
    ('agente_offline', 'agent_offline', False, 'sem comunicação'),
    ('plataforma', 'platform_delay', True, 'atraso'),
    ('registro_manual', 'other', True, 'cortesia'),
    ('registro_manual', 'console_failure', True, 'registro da equipe'),
]


def test_nenhum_passo_mexe_no_console_com_sessao_ou_preparo(world, freeze):
    """Cada tipo de falha, sem e com sessão ativa (e com preparo em andamento)."""
    rid = _reservation(world, freeze)
    freeze(at(2, 7, 0))
    other = login(make_user('outro_agora'))
    second = reserve(other, world, 10, 'scheduled', at(2, 9)).json()['id']
    freeze(at(2, 8, 5))
    author = make_user('autor_agora')['id']
    assert {c for c, *_ in [*PREP_CASES, *INCIDENT_CASES]} == set(console_now.FAILURES)

    def check(expected):
        with tx() as conn:
            idle = console_now.snapshot(conn, show_sessions=True)['consoles'][0]['failure']
            assert idle['code'] == expected and idle['steps'] == list(console_now.FAILURES[expected][3])
            session = _session(conn, second, world)
            busy = console_now.snapshot(conn, show_sessions=True)['consoles'][0]
            assert busy['state'] == 'sessao' and busy['failure']['steps'] == list(console_now.BUSY_STEPS), expected
            conn.execute('delete from game_sessions where id=%s', (session['id'],))
            conn.execute("update reservations set status='confirmed' where id=%s", (second,))
            conn.execute('''insert into console_preparations(reservation_id,console_id,attempt_until)
                values (%s,%s,clock_timestamp() + interval '1 minute')''', (second, world['console']['id']))
            preparing = console_now.snapshot(conn, show_sessions=False)['consoles'][0]
            assert preparing['state'] != 'livre' and preparing['failure']['steps'] == list(console_now.BUSY_STEPS), expected
            conn.execute('delete from console_preparations where reservation_id=%s', (second,))

    with tx() as conn:
        _prep(conn, rid, world, status='failed', failed_at=timeutil.now())
        conn.execute("update reservations set status='needs_resolution' where id=%s", (rid,))
    for code, message in PREP_CASES:
        with tx() as conn:
            conn.execute('update console_preparations set last_message=%s where reservation_id=%s', (message, rid))
        check(code)
    with tx() as conn:
        conn.execute('delete from console_preparations where reservation_id=%s', (rid,))
    for code, kind, manual, description in INCIDENT_CASES:
        with tx() as conn:
            conn.execute('delete from service_incidents')
            insert(conn, 'service_incidents', {'console_id': world['console']['id'], 'kind': kind, 'description': description,
                                               'created_by': author if manual else None, 'started_at': timeutil.now()})
        check(code)
    for step in console_now.FAILURES['registro_manual'][3] + console_now.FAILURES['plataforma'][3]:
        assert 'cancele' not in step


def test_limpeza_pendente_e_recibo_antigo_nunca_aparecem_livre(world, freeze):
    rid = _reservation(world, freeze)
    with tx() as conn:
        session = _session(conn, rid, world, status='ended')
        conn.execute('update game_sessions set agent_cleanup_pending=true, ended_at=%s where id=%s',
                     (timeutil.now() - timedelta(minutes=5), session['id']))
    api = _staff('chefe')
    card = _card(api)[1]
    assert card['state'] == 'limpeza' and card['note'] and card['failure']['code'] == 'limpeza_pendente'
    assert card['failure']['steps'] == list(console_now.FAILURES['limpeza_pendente'][3])
    with tx() as conn:
        conn.execute('delete from game_sessions')
        _prep(conn, rid, world, attempts=1, status='failed', failed_at=timeutil.now() - timedelta(days=3))
        conn.execute("update reservations set status='cancelled' where id=%s", (rid,))
        conn.execute('''insert into preparation_cleanup_receipts(preparation_id,reservation_id,console_id,attempt)
            select id,reservation_id,console_id,1 from console_preparations where reservation_id=%s''', (rid,))
    card = _card(api)[1]
    assert card['state'] == 'limpeza' and card['failure'] is None and 'Acione o suporte' in card['note']


def test_preparo_parado_por_limpeza_tem_motivo(world, freeze):
    rid = _reservation(world, freeze)
    with tx() as conn:
        _prep(conn, rid, world, last_message=preparation.CLEANUP_BLOCKED)
    card = _card(_staff('chefe'))[1]
    assert card['state'] == 'limpeza' and card['failure']['code'] == 'limpeza_pendente'
    assert card['failure']['steps'] == list(console_now.BUSY_STEPS)


def test_aparelho_compartilhado_nao_aparece_livre(world, freeze):
    rid = _reservation(world, freeze)
    with tx() as conn:
        device = conn.execute('select physical_device_id d from consoles where id=%s', (world['console']['id'],)).fetchone()['d']
        insert(conn, 'consoles', {'code': 'PS5-02', 'name': 'Gêmeo', 'platform_id': world['platform']['id'],
                                  'status': 'online', 'agent_id': world['agent']['id'], 'physical_device_id': device})
        _session(conn, rid, world)
    body = _card(_staff('chefe'))[0]
    twin = body['consoles'][1]
    assert twin['state'] == 'sessao' and 'PS5-01' in twin['note'] and twin['session'] is None


@pytest.mark.parametrize('status,state', [('disabled', 'desativado'), ('maintenance', 'manutencao')])
def test_console_retirado_nao_vira_offline_com_falha(world, freeze, status, state):
    freeze(at(2, 8))
    with tx() as conn:
        conn.execute("update console_agents set status='offline', last_heartbeat_at=%s", (timeutil.now(),))
        conn.execute('update consoles set status=%s where id=%s', (status, world['console']['id']))
    card = _card(_staff('chefe'))[1]
    assert card['state'] == state and card['failure'] is None


def test_sem_sessoes_nao_vaza_sessao_preparo_nem_reserva(world, freeze):
    rid = _reservation(world, freeze)
    api = _staff('operador_agora', 'operator', **{'menu:sessoes': False})
    freeze(at(2, 8))
    assert _card(api)[1]['next_reservation_at'] is None
    freeze(at(2, 8, 12))
    with tx() as conn:
        _session(conn, rid, world)
    body, card = _card(api)
    assert card['state'] == 'sessao' and card['session'] is None and card['preparation'] is None
    text = json.dumps(body, ensure_ascii=False)
    assert 'ma••••a' not in text and 'GTA VI' not in text
    assert Api().get('/admin/console-now').status_code in (401, 403)


def test_gemeos_cada_cartao_mostra_o_que_e_seu(world, freeze):
    rid = _reservation(world, freeze)
    freeze(at(2, 7, 0))
    other = login(make_user('outro_gemeo'))
    second = reserve(other, world, 10, 'scheduled', at(2, 9)).json()['id']
    assert pay(other, second).status_code == 200
    freeze(at(2, 8, 40))
    with tx() as conn:
        device = conn.execute('select physical_device_id d from consoles where id=%s', (world['console']['id'],)).fetchone()['d']
        twin = insert(conn, 'consoles', {'code': 'PS5-02', 'name': 'Gêmeo', 'platform_id': world['platform']['id'],
                                         'status': 'online', 'agent_id': world['agent']['id'], 'physical_device_id': device})
        _session(conn, rid, world)
        conn.execute('update reservations set console_id=%s where id=%s', (twin['id'], second))
        # Pendente e ainda não iniciado: com tentativa ativa o próprio banco recusa o aparelho em uso.
        conn.execute('delete from console_preparations where reservation_id=%s', (second,))
        insert(conn, 'console_preparations', {'reservation_id': second, 'console_id': twin['id']})
        conn.execute("""insert into service_incidents(console_id,kind,description,started_at)
            values (%s,'stream_failure','x',%s), (%s,'stream_failure','x',%s)""",
                     (world['console']['id'], timeutil.now(), twin['id'], timeutil.now()))
    first, pair = _card(_staff('chefe'))[0]['consoles']
    assert first['session']['game'] == 'GTA VI' and first['preparation'] is None and 'PS5-02' in first['note']
    assert pair['preparation']['game'] == 'GTA VI' and pair['session'] is None and 'PS5-01' in pair['note']
    assert first['failure']['steps'] == pair['failure']['steps'] == list(console_now.BUSY_STEPS)


def test_agente_e_proprietario_no_cartao_sem_dados_pessoais(world, freeze):
    freeze(at(2, 8))
    owner = make_user('dono_agora', email='dono.segredo@teste.com', roles=('client', 'owner'))
    deleted_owner = make_user('dono_apagado', roles=('client', 'owner'))
    with tx() as conn:
        insert(conn, 'consoles', {'code': 'PS5-02', 'name': 'Console do Dono', 'platform_id': world['platform']['id'],
                                  'status': 'online', 'agent_id': world['agent']['id'], 'owner_user_id': owner['id']})
        insert(conn, 'consoles', {'code': 'PS5-03', 'name': 'Console sem Agente', 'platform_id': world['platform']['id'],
                                  'status': 'online', 'owner_user_id': deleted_owner['id']})
        conn.execute('update users set deleted_at=now() where id=%s', (deleted_owner['id'],))

    # Operador com Consoles liberado (sem Sessões) vê agente e proprietário público, igual /admin/consoles.
    api = _staff('operador_agora', 'operator', **{'menu:sessoes': False})
    body = _card(api)[0]
    by_code = {c['code']: c for c in body['consoles']}
    assert by_code['PS5-01']['agent_name'] == world['agent']['name']
    assert by_code['PS5-01']['owner_name'] == 'Time de Fora'
    assert by_code['PS5-02']['agent_name'] == world['agent']['name']
    assert by_code['PS5-02']['owner_name'] == 'dono_agora'
    assert by_code['PS5-03']['agent_name'] is None
    assert by_code['PS5-03']['owner_name'] is None
    text = json.dumps(body, ensure_ascii=False)
    assert 'dono.segredo@teste.com' not in text and 'Pessoa dono_agora' not in text
    assert 'owner_user_id' not in text and str(owner['id']) not in text

