"""Card 511: excluir console solta só o vínculo daquele console; conta PSN desativada não conta como concluída."""
from datetime import timedelta

import pytest

from app.core import security, timeutil
from app.core.db import all_, insert, one, tx
from conftest import admin_api
from test_owner import _create_existing_ps4_console, _owner


def _cenario():
    api, user = _owner('dono_511')
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('psapp_link_enabled','false') "
                     "on conflict(key) do update set value='false'")
        acc = insert(conn, 'psn_accounts', {'label': 'conta-511', 'status': 'linked', 'owner_user_id': user['id'],
                     'credentials_enc': security.encrypt('{"access_token":"A","refresh_token":"R","expires_at":9999999999}')})
        conn.execute('update psn_accounts set sony_tested_at=now() where id=%s', (acc['id'],))
    old = str(_create_existing_ps4_console(user['id'], 'C511-1', 'Antigo')['id'])
    other = str(_create_existing_ps4_console(user['id'], 'C511-3', 'Outro console')['id'])
    for cid in (old, other):
        r = api.put(f'/owner/consoles/{cid}/connection', json={'psn_account_id': str(acc['id'])})
        assert r.status_code == 200, r.text
    return api, user, str(acc['id']), old, other


def _requested(cid):
    with tx() as conn:
        return one(conn, 'select owner_requested_psn_account_id acc from consoles where id=%s', (cid,))['acc']


def _desativar(aid):
    staff, _ = admin_api('chefe_511')
    r = staff.patch(f'/admin/psn-accounts/{aid}', json={'status': 'disabled'})
    assert r.status_code == 200, r.text
    return staff


def test_excluir_console_solta_so_o_vinculo_dele(world):
    api, user, aid, old, other = _cenario()
    assert api.delete(f'/owner/consoles/{old}').status_code == 200
    assert _requested(old) is None
    assert str(_requested(other)) == aid            # o outro console do mesmo dono continua com a conta
    new = str(_create_existing_ps4_console(user['id'], 'C511-2', 'Novo')['id'])
    assert _requested(new) is None
    state = api.get(f'/owner/consoles/{new}/review').json()['step2']
    assert state['account_selected'] is False and state['sony_linked'] is False and state['sony_tested'] is False
    with tx() as conn:   # a conta não é apagada nem perde o login
        row = one(conn, 'select status, sony_tested_at from psn_accounts where id=%s', (aid,))
    assert row['status'] == 'linked' and row['sony_tested_at'] is not None


def test_conta_desativada_nao_pode_ser_escolhida_para_console(world):
    api, user, aid, _, _ = _cenario()
    new = str(_create_existing_ps4_console(user['id'], 'C511-2', 'Novo')['id'])
    _desativar(aid)
    r = api.put(f'/owner/consoles/{new}/connection', json={'psn_account_id': aid})
    assert r.status_code == 409 and r.json()['code'] == 'account_disabled', r.text
    assert _requested(new) is None


@pytest.mark.parametrize('path', ['ps5-query', 'login/start', 'test'])
def test_conta_desativada_responde_com_a_mensagem_correta(world, path):
    api, _, aid, _, _ = _cenario()
    _desativar(aid)
    r = api.post(f'/owner/psn-accounts/{aid}/{path}', json={})
    assert r.status_code == 409 and r.json()['code'] == 'account_disabled', r.text
    assert 'desativada' in r.json()['detail'] and 'reativar' in r.json()['detail']


def test_listas_nao_marcam_sony_testada_em_conta_desativada(world):
    api, _, aid, _, _ = _cenario()
    staff = _desativar(aid)
    for client, url in ((api, '/owner/psn-accounts'), (staff, '/admin/psn-accounts')):
        row = next(a for a in client.get(url).json() if a['id'] == aid)
        assert row['status'] == 'disabled' and row['sony_tested'] is False and row['ps5_queried'] is False, (url, row)


def test_excluir_console_nao_deixa_periodo_de_jogo_vinculado(world):
    api, user = _owner('dono_511_jogos')
    old = str(_create_existing_ps4_console(user['id'], 'C511-J', 'Com jogos')['id'])
    other = str(_create_existing_ps4_console(user['id'], 'C511-K', 'Outro')['id'])
    now = timeutil.now()
    with tx() as conn:
        for cid in (old, other):
            for days, status in ((-3, 'active'), (2, 'pending_review')):
                insert(conn, 'console_game_assignments', {'console_id': cid, 'game_id': world['game']['id'], 'status': status,
                       'starts_at': now + timedelta(days=days), 'ends_at': now + timedelta(days=days, hours=2)})
    assert api.delete(f'/owner/consoles/{old}').status_code == 200
    with tx() as conn:
        def statuses(cid):
            return sorted(r['status'] for r in all_(conn, 'select status from console_game_assignments where console_id=%s', (cid,)))
        assert statuses(old) == ['archived', 'archived']              # guardados como histórico, sem vínculo
        assert statuses(other) == ['active', 'pending_review']        # o outro console não muda


def test_meus_jogos_nao_lista_jogo_que_so_existia_no_console_excluido(world):
    api, user = _owner('dono_511_meus')
    old = str(_create_existing_ps4_console(user['id'], 'C511-L', 'Antigo')['id'])

    def draft(title):
        r = api.post(f'/owner/consoles/{old}/game-drafts', json={'title': title})
        assert r.status_code == 201, r.text
        return r.json()['id']

    orphan, fresh, removed = draft('Jogo so do console antigo'), draft('Jogo sem periodo'), draft('Jogo fora do catalogo')
    now = timeutil.now()
    with tx() as conn:
        insert(conn, 'console_game_assignments', {'console_id': old, 'game_id': orphan, 'status': 'pending_review',
               'starts_at': now + timedelta(days=2), 'ends_at': now + timedelta(days=2, hours=2)})
        conn.execute('update games set deleted_at=%s where id=%s', (now, removed))
    assert api.delete(f'/owner/consoles/{old}').status_code == 200
    new = str(_create_existing_ps4_console(user['id'], 'C511-M', 'Novo')['id'])

    def mine():
        data = api.get(f'/owner/consoles/{new}/games').json()
        return {g['id']: g.get('only_deleted_console', False) for g in data['owned_games']}

    titles = [a['title'] for a in api.get(f'/owner/consoles/{new}/games').json()['assignments']]
    assert not [t for t in titles if t.startswith('Jogo ')], titles   # nenhum período do console excluído
    assert mine() == {orphan: True, fresh: False}     # órfão fica só como opção de período, fora de "Meus jogos"
    r = api.post(f'/owner/consoles/{new}/games', json={'game_id': orphan, 'starts_at': (now + timedelta(days=3)).isoformat(),
                                                       'ends_at': (now + timedelta(days=3, hours=2)).isoformat()})
    assert r.status_code == 201, r.text
    assert mine()[orphan] is False                    # escolhido de novo: volta a aparecer
    with tx() as conn:                                # o catálogo não muda
        assert one(conn, 'select deleted_at, status from games where id=%s', (orphan,)) == {'deleted_at': None, 'status': 'draft'}


def test_console_recadastrado_sem_jogos_nao_tem_reconhecimento_a_enviar(world):
    api, user = _owner('dono_511_reconhece')
    old = str(_create_existing_ps4_console(user['id'], 'C511-N', 'Antigo')['id'])
    now = timeutil.now()
    with tx() as conn:
        insert(conn, 'console_game_assignments', {'console_id': old, 'game_id': world['game']['id'], 'status': 'active',
               'starts_at': now - timedelta(days=1), 'ends_at': now + timedelta(days=1)})
        insert(conn, 'game_launch_scripts', {'console_id': old, 'game_id': world['game']['id'], 'title_id': 'CUSA00001'})
    assert api.delete(f'/owner/consoles/{old}').status_code == 200
    new = str(_create_existing_ps4_console(user['id'], 'C511-N', 'Antigo')['id'])
    with tx() as conn:                                # isola o console novo do período que o helper cria
        conn.execute("update console_game_assignments set status='archived' where console_id=%s", (new,))
    detections = api.get(f'/owner/consoles/{new}/review').json()['detections']
    assert (detections['total'], detections['unsent']) == (0, 0)
    r = api.post(f'/owner/consoles/{new}/launch-scripts/submit')
    assert r.status_code == 409, r.text
