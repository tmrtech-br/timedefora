"""Card #337: integração PostgreSQL do vínculo Cloud PS5 (admin, proprietário, recriação, D4 e D6)."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import psycopg
import pytest
from psycopg.types.json import Jsonb

from app.core import security
from app.core.db import insert, one, tx
from app.core.errors import AppError
from app.services import ps5_cloud, ps5_cloud_discovery, ps5_selection, psapp_flow, psapp_inventory, psapp_link
from conftest import admin_api, enrollment_payload, login, make_user
from test_psapp_link_data import activate, link_world


@pytest.fixture(autouse=True)
def _guard_de_console_de_proprietario_fora_do_escopo(monkeypatch):
    """Estes testes exercitam serviços/rotas de conexão em consoles com dono; o guard do card 396 tem testes próprios."""
    from app.routers import admin as admin_routes
    monkeypatch.setattr(admin_routes, '_deny_owner_console', lambda *a, **k: None)


def _mock_agent_cloud(monkeypatch, agent_id, clients_by_account):
    with tx() as conn:
        conn.execute(
            "update console_agents set is_simulated=false, endpoint_url=%s, outbound_token_enc=%s where id=%s",
            ('https://agent.invalid', security.encrypt('synthetic-agent-token'), agent_id),
        )

    def fake_req(target, suffix, method='POST', payload=None):
        if suffix == '/':
            return {'capabilities': ['ps5_psn_v1', 'ps5_cloud_v1', 'cloud_suspension_v1']}
        if suffix.endswith('/app-link/clients'):
            acc_id = suffix.split('/')[-3]
            return {'result': 'success', 'clients': clients_by_account.get(acc_id, [])}
        raise AssertionError(f'Unexpected agent call: {method} {suffix}')

    monkeypatch.setattr(ps5_cloud_discovery, '_agent_request', fake_req)


def test_admin_cloud_binding_lifecycle_rename_and_context_invalidation(link_world, monkeypatch):
    w = link_world
    cid, aid = w['console']['id'], w['account']['id']
    activate(w)
    _mock_agent_cloud(monkeypatch, w['agent']['id'], {
        str(aid): [{'platform': 'PS5', 'duid': 'cloud-duid-admin-1', 'name': 'PS5 Principal', 'cloud_ready': True}],
    })
    api, _ = admin_api('card337_admin')

    # Antes do vínculo: resumo indica missing; simulated não exige vínculo Cloud (sem aparelho real),
    # mas método real (remote_play_direct) bloqueia publicação com psapp_link_enabled=True (D4).
    before = api.get(f'/admin/consoles/{cid}')
    assert before.status_code == 200
    assert before.json()['cloud_binding']['status'] == 'missing'
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('psapp_link_enabled',%s) "
                     "on conflict (key) do update set value=excluded.value", (Jsonb(True),))
        ps5_cloud.require_publish_cloud_binding(conn, cid)  # simulated: sem bloqueio
        conn.execute("update console_connection_configs set method='remote_play_direct' where console_id=%s", (cid,))
        with pytest.raises(AppError) as pub_err:
            ps5_cloud.require_publish_cloud_binding(conn, cid)
        assert pub_err.value.code == 'ps5_cloud_binding_required'

    # Descoberta e confirmação explícita.
    opts = api.post(f'/admin/consoles/{cid}/ps5-cloud-options', json={'account_id': str(aid)})
    assert opts.status_code == 200, opts.text
    assert 'cloud-duid-admin-1' not in opts.text
    option_id = opts.json()['options'][0]['option_id']

    saved = api.put(f'/admin/consoles/{cid}/ps5-cloud-binding', json={
        'account_id': str(aid), 'option_id': option_id, 'confirmed': True,
    })
    assert saved.status_code == 200, saved.text
    assert saved.json()['status'] == 'active'
    assert saved.json()['display_name'] == 'PS5 Principal'

    # D4: agora a publicação não é mais bloqueada pelo vínculo Cloud.
    with tx() as conn:
        ps5_cloud.require_publish_cloud_binding(conn, cid)

    # Dispatch resolve o envelope ps5_cloud_v1 com o DUID Cloud.
    ref = SimpleNamespace(console_id=str(cid), platform_code='PS5')
    env = ps5_cloud.binding_for_dispatch(ref, {'capabilities': ['ps5_cloud_v1']})
    assert env is not None and env['cloud_duid'] == 'cloud-duid-admin-1'

    # Renomear name e code do console PRESERVA o vínculo Cloud!
    renamed = api.patch(f'/admin/consoles/{cid}', json={'name': 'PS5 Renomeado', 'code': 'PS5-REN-337'})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()['cloud_binding']['status'] == 'active'
    assert ps5_cloud.binding_for_dispatch(ref, {'capabilities': ['ps5_cloud_v1']})['cloud_duid'] == 'cloud-duid-admin-1'

    # Revogar vínculo PS App invalida automaticamente o vínculo Cloud via trigger.
    with tx() as conn:
        state = psapp_link.state(conn, aid)
        psapp_link.mark_state(conn, aid, 'revoked', expected_revision=state['revision'])
        summary = ps5_cloud.cloud_binding_summary(conn, cid)
    assert summary['status'] == 'psapp_required'
    assert ps5_cloud.binding_for_dispatch(ref, {'capabilities': ['ps5_cloud_v1']}) is None


def test_recreate_console_suggests_reconfirmation_only_for_same_hardware_never_by_code(link_world, monkeypatch):
    w = link_world
    cid, aid = w['console']['id'], w['account']['id']
    activate(w)
    _mock_agent_cloud(monkeypatch, w['agent']['id'], {
        str(aid): [{'platform': 'PS5', 'duid': 'cloud-duid-hw-1', 'name': 'PS5 Hardware', 'cloud_ready': True}],
    })
    api, _ = admin_api('card337_recreate')
    with tx() as conn:
        plat = one(conn, "select id from platforms where code='PS5'")['id']
        phys = one(conn, 'select physical_device_id from consoles where id=%s', (cid,))['physical_device_id']
        conn.execute("update physical_console_devices set hardware_key=public.console_serial_key(%s,'SER-337-ABC') where id=%s",
                     (plat, phys))
        conn.execute("update consoles set serial_number='SER-337-ABC' where id=%s", (cid,))
        conn.execute('delete from console_game_assignments where console_id=%s', (cid,))

    opts = api.post(f'/admin/consoles/{cid}/ps5-cloud-options', json={'account_id': str(aid)})
    assert api.put(f'/admin/consoles/{cid}/ps5-cloud-binding', json={
        'account_id': str(aid), 'option_id': opts.json()['options'][0]['option_id'], 'confirmed': True,
    }).status_code == 200

    # Card 513: excluir o ÚLTIMO console da conta revoga o PlayStation App; outro console a mantém em uso.
    with tx() as conn:
        insert(conn, 'consoles', {'code': 'PS5-KEEP', 'name': 'PS5 que mantem a conta', 'platform_id': plat,
                                  'status': 'offline', 'owner_requested_psn_account_id': aid})

    # Exclui console -> trigger invalida o vínculo e libera unicidade GiST.
    assert api.delete(f'/admin/consoles/{cid}', json={'reason': 'Recriacao de teste'}).status_code == 200
    with tx() as conn:
        row = one(conn, 'select invalidated_at, invalidation_reason from ps5_cloud_bindings where console_id=%s', (cid,))
        assert row['invalidated_at'] is not None and row['invalidation_reason'] == 'console_deleted'

    # Recria com o MESMO serial (mesmo physical_device_id) -> sugere reconfirmação explícita.
    same_hw = api.post('/admin/consoles', json={
        'code': 'PS5-NEW-HW', 'name': 'PS5 Mesmo Serial', 'platform_code': 'PS5', 'serial_number': 'SER-337-ABC',
    }).json()
    with tx() as conn:
        conn.execute("update console_connection_configs set agent_id=%s, psn_account_id=%s where console_id=%s",
                     (w['agent']['id'], aid, same_hw['id']))
    opts_same = api.post(f"/admin/consoles/{same_hw['id']}/ps5-cloud-options", json={'account_id': str(aid)}).json()
    assert opts_same['options'][0]['previously_linked_on_hardware'] is True

    # Recria sem o mesmo serial (mesmo code antigo, novo physical_device_id) -> NÃO sugere vínculo antigo.
    diff_hw = api.post('/admin/consoles', json={
        'code': w['console']['code'], 'name': 'PS5 Outro Aparelho', 'platform_code': 'PS5',
    }).json()
    with tx() as conn:
        conn.execute("update console_connection_configs set agent_id=%s, psn_account_id=%s where console_id=%s",
                     (w['agent']['id'], aid, diff_hw['id']))
    opts_diff = api.post(f"/admin/consoles/{diff_hw['id']}/ps5-cloud-options", json={'account_id': str(aid)}).json()
    assert opts_diff['options'][0]['previously_linked_on_hardware'] is False


def test_owner_proposal_requires_admin_approval_and_trigger_blocks_unapproved_activation(link_world, monkeypatch):
    w = link_world
    owner_user = make_user('card337_owner', roles=('client',))
    other_owner = make_user('card337_other_owner', roles=('client',))
    cid, aid = w['console']['id'], w['account']['id']
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=%s, owner_onboarding_agent_id=%s, owner_requested_psn_account_id=%s where id=%s',
                     (owner_user['id'], w['agent']['id'], aid, cid))
        conn.execute('update psn_accounts set owner_user_id=%s where id=%s', (owner_user['id'], aid))
    activate(w)
    _mock_agent_cloud(monkeypatch, w['agent']['id'], {
        str(aid): [{'platform': 'PS5', 'duid': 'cloud-duid-owner-1', 'name': 'PS5 do Dono', 'cloud_ready': True}],
    })

    owner_client = login(owner_user)
    other_client = login(other_owner)
    for client in (owner_client, other_client):
        terms = client.get('/owner/program-terms').json()
        assert client.post('/owner/self-enroll', json=enrollment_payload(terms)).status_code == 200

    # Outro proprietário não acessa.
    assert other_client.post(f'/owner/consoles/{cid}/ps5-cloud-options', json={'account_id': str(aid)}).status_code == 404

    # Proprietário descobre e propõe o PS5 Cloud.
    opts = owner_client.post(f'/owner/consoles/{cid}/ps5-cloud-options', json={'account_id': str(aid)})
    assert opts.status_code == 200, opts.text
    saved = owner_client.put(f'/owner/consoles/{cid}/ps5-cloud-binding', json={
        'account_id': str(aid), 'option_id': opts.json()['options'][0]['option_id'], 'confirmed': True,
    })
    assert saved.status_code == 200, saved.text
    assert saved.json()['status'] == 'proposed'

    # Trigger no banco impede promover proposta ainda não aprovada para console_connection_configs.
    with tx() as conn:
        proposal_id = one(conn, 'select owner_ps5_cloud_binding_id from consoles where id=%s', (cid,))['owner_ps5_cloud_binding_id']
        assert proposal_id is not None
        with pytest.raises(psycopg.errors.CheckViolation):
            with conn.transaction():
                conn.execute('update console_connection_configs set ps5_cloud_binding_id=%s where console_id=%s',
                             (proposal_id, cid))

    # Aprovação do admin libera e promove o vínculo Cloud.
    admin_user = make_user('card337_super', roles=('client', 'superadmin'))
    with tx() as conn:
        ps5_cloud.approve_owner_cloud_binding(conn, cid, admin_user['id'])
        summary = ps5_cloud.cloud_binding_summary(conn, cid)
    assert summary['status'] == 'active'
    ref = SimpleNamespace(console_id=str(cid), platform_code='PS5')
    assert ps5_cloud.binding_for_dispatch(ref, {'capabilities': ['ps5_cloud_v1']})['cloud_duid'] == 'cloud-duid-owner-1'


def test_d6_inventory_uses_cloud_duid_not_remote_play_duid(link_world, monkeypatch):
    w = link_world
    cid, aid = w['console']['id'], w['account']['id']
    activate(w)
    _mock_agent_cloud(monkeypatch, w['agent']['id'], {
        str(aid): [{'platform': 'PS5', 'duid': 'cloud-duid-for-inv-9', 'name': 'PS5 Inv', 'cloud_ready': True}],
    })
    with tx() as conn:
        ps5_selection.persist_resolved_selection('cd' * 32, cid, aid, destination='configuration', conn=conn)
        conn.execute("insert into global_settings(key,value) values ('psapp_link_enabled',%s) "
                     "on conflict (key) do update set value=excluded.value", (Jsonb(True),))
    send = Mock(return_value={'result': 'success', 'codes': ['PPSA12345']})
    monkeypatch.setattr(psapp_flow, '_send', send)
    monkeypatch.setattr(psapp_flow, '_transport', lambda *_a: ('https://agent.invalid', 'tok'))
    monkeypatch.setattr(psapp_inventory, 'schedule_refresh', lambda *_a, **_kw: None)

    api, _ = admin_api('card337_inv_admin')
    opts = api.post(f'/admin/consoles/{cid}/ps5-cloud-options', json={'account_id': str(aid)})
    assert api.put(f'/admin/consoles/{cid}/ps5-cloud-binding', json={
        'account_id': str(aid), 'option_id': opts.json()['options'][0]['option_id'], 'confirmed': True,
    }).status_code == 200

    psapp_inventory.games(w['p'], aid, cid, refresh=True)
    send.assert_called_once()
    sent_payload = send.call_args.args[2]
    assert sent_payload['duid'] == 'cloud-duid-for-inv-9'
    assert sent_payload['duid'] != 'cd' * 32


def test_r1_suspension_blocks_owner_remove_and_duid_swap_but_allows_binding_missing(link_world, monkeypatch):
    """R1: suspensão Cloud ativa bloqueia remoção pelo proprietário e troca de DUID;
    quando o agente devolve cloud_binding_missing (active=False), permite continuar."""
    from app.services import cloud_suspension

    w = link_world
    owner_user = make_user('card337_r1_owner', roles=('client',))
    cid, aid = w['console']['id'], w['account']['id']
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=%s, owner_onboarding_agent_id=%s, owner_requested_psn_account_id=%s where id=%s',
                     (owner_user['id'], w['agent']['id'], aid, cid))
        conn.execute('update psn_accounts set owner_user_id=%s where id=%s', (owner_user['id'], aid))
    activate(w)
    _mock_agent_cloud(monkeypatch, w['agent']['id'], {
        str(aid): [
            {'platform': 'PS5', 'duid': 'cloud-duid-r1-a', 'name': 'PS5 Um', 'cloud_ready': True},
            {'platform': 'PS5', 'duid': 'cloud-duid-r1-b', 'name': 'PS5 Dois', 'cloud_ready': True},
        ],
    })
    owner_client = login(owner_user)
    terms = owner_client.get('/owner/program-terms').json()
    assert owner_client.post('/owner/self-enroll', json=enrollment_payload(terms)).status_code == 200
    admin_client, _ = admin_api('card337_r1_admin')

    # Vínculo inicial (sem suspensão).
    monkeypatch.setattr(cloud_suspension, 'status', lambda _cid: {'active': False, 'blocked_until': None})
    opts = owner_client.post(f'/owner/consoles/{cid}/ps5-cloud-options', json={'account_id': str(aid)}).json()
    opt_a = next(o['option_id'] for o in opts['options'] if o['name'] == 'PS5 Um')
    opt_b = next(o['option_id'] for o in opts['options'] if o['name'] == 'PS5 Dois')
    assert owner_client.put(f'/owner/consoles/{cid}/ps5-cloud-binding', json={
        'account_id': str(aid), 'option_id': opt_a, 'confirmed': True,
    }).status_code == 200

    # Ativa suspensão Cloud no agente: proprietário não pode remover NEM trocar o DUID.
    monkeypatch.setattr(cloud_suspension, 'status', lambda _cid: {'active': True, 'blocked_until': '2026-12-15T12:00:00+00:00'})
    del_resp = owner_client.delete(f'/owner/consoles/{cid}/ps5-cloud-binding', json={'reason': 'Tentando remover suspenso'})
    assert del_resp.status_code == 409 and del_resp.json()['code'] == 'cloud_suspension_active'

    swap_owner = owner_client.put(f'/owner/consoles/{cid}/ps5-cloud-binding', json={
        'account_id': str(aid), 'option_id': opt_b, 'confirmed': True,
    })
    assert swap_owner.status_code == 409 and swap_owner.json()['code'] == 'cloud_suspension_active'

    # Admin também não pode substituir DUID enquanto houver suspensão ativa.
    opts_admin = admin_client.post(f'/admin/consoles/{cid}/ps5-cloud-options', json={'account_id': str(aid)}).json()
    opt_admin_b = next(o['option_id'] for o in opts_admin['options'] if o['name'] == 'PS5 Dois')
    swap_admin = admin_client.put(f'/admin/consoles/{cid}/ps5-cloud-binding', json={
        'account_id': str(aid), 'option_id': opt_admin_b, 'confirmed': True,
    })
    assert swap_admin.status_code == 409 and swap_admin.json()['code'] == 'cloud_suspension_active'

    # Fail-open controlado quando cloud_suspension.status devolve cloud_binding_missing (active=False).
    monkeypatch.setattr(cloud_suspension, 'status',
                        lambda _cid: {'active': False, 'blocked_until': None, 'cloud_binding_missing': True})
    ok_del = owner_client.delete(f'/owner/consoles/{cid}/ps5-cloud-binding', json={'reason': 'Remocao sem vinculo no agente'})
    assert ok_del.status_code == 200


def test_r2_remove_orphan_db_binding_protects_active_and_other_agent_and_cleans_real_orphan(link_world, monkeypatch):
    """R2: remove_orphan(source='db_binding') recusa vínculo ativo ou de outro agente e limpa órfão real."""
    from app.core.db import insert
    from app.services import cloud_suspension

    w = link_world
    cid, aid, agid = w['console']['id'], w['account']['id'], w['agent']['id']
    activate(w)
    _mock_agent_cloud(monkeypatch, agid, {
        str(aid): [{'platform': 'PS5', 'duid': 'cloud-duid-r2-1', 'name': 'PS5 R2', 'cloud_ready': True}],
    })
    monkeypatch.setattr(cloud_suspension, 'status', lambda _cid: {'active': False, 'blocked_until': None})
    api, _ = admin_api('card337_r2_admin')
    opts = api.post(f'/admin/consoles/{cid}/ps5-cloud-options', json={'account_id': str(aid)}).json()
    assert api.put(f'/admin/consoles/{cid}/ps5-cloud-binding', json={
        'account_id': str(aid), 'option_id': opts['options'][0]['option_id'], 'confirmed': True,
    }).status_code == 200

    with tx() as conn:
        active_id = str(one(conn, 'select id from ps5_cloud_bindings where console_id=%s and invalidated_at is null', (cid,))['id'])
        other_agent = insert(conn, 'console_agents', {'name': 'outro-agente-r2', 'host_name': 'other', 'is_simulated': False, 'status': 'online'})

    # 1) Vínculo ativo NÃO pode ser removido por /cloud-orphans/remove (409 not_an_orphan).
    resp_active = api.post(f'/admin/agents/{agid}/cloud-orphans/remove', json={
        'source': 'db_binding', 'key': active_id, 'confirm_key': active_id,
        'reason': 'Tentativa indevida em vinculo ativo',
    })
    assert resp_active.status_code == 409 and resp_active.json()['code'] == 'not_an_orphan'
    with tx() as conn:
        assert one(conn, 'select invalidated_at from ps5_cloud_bindings where id=%s', (active_id,))['invalidated_at'] is None

    # 2) Transforma o registro em órfão real no banco (sem referência em console_connection_configs).
    with tx() as conn:
        conn.execute('update console_connection_configs set ps5_cloud_binding_id=null where console_id=%s', (cid,))

    # 3) Outro agente NÃO pode remover órfão que não lhe pertence (404).
    resp_wrong_agent = api.post(f"/admin/agents/{other_agent['id']}/cloud-orphans/remove", json={
        'source': 'db_binding', 'key': active_id, 'confirm_key': active_id,
        'reason': 'Tentativa em agente errado',
    })
    assert resp_wrong_agent.status_code == 404

    # 4) O agente dono do órfão consegue limpar com confirmação exata.
    resp_ok = api.post(f'/admin/agents/{agid}/cloud-orphans/remove', json={
        'source': 'db_binding', 'key': active_id, 'confirm_key': active_id,
        'reason': 'Limpeza confirmada de vinculo orfao',
    })
    assert resp_ok.status_code == 200
    with tx() as conn:
        row = one(conn, 'select invalidated_at, invalidation_reason from ps5_cloud_bindings where id=%s', (active_id,))
        assert row['invalidated_at'] is not None and row['invalidation_reason'] == 'orphan_cleaned'


def _mock_remote_play_discovery(monkeypatch, duid, display_name):
    import json
    import time
    from app.services import ps5_discovery

    monkeypatch.setattr(
        ps5_discovery,
        '_agent_request',
        lambda _target, suffix, method='GET', payload=None: {'capabilities': ['ps5_psn_v1', 'ps5_cloud_v1']},
    )

    def fake_discover(console_id, account_id, *, owner_user_id=None, agent_id=None):
        with tx() as conn:
            c, a = ps5_discovery._context(conn, console_id, account_id, owner_user_id, agent_id=agent_id)
            opt = security.encrypt(json.dumps({
                'display_name': display_name,
                'purpose': 'ps5-discovery-v1',
                'binding': ps5_discovery._binding(c, a),
                'expires': int(time.time()) + 300,
                'duid': duid,
            }))
        return {'options': [{'name': display_name, 'platform': 'PS5', 'remoteplay_enabled': True, 'option_id': opt}]}

    monkeypatch.setattr(ps5_discovery, 'discover', fake_discover)


def test_card346_admin_unified_save_binds_remote_play_and_cloud_on_new_console(link_world, monkeypatch):
    """Card #346 (A): admin salva agente, conta, Remote Play e vínculo Cloud em um único PUT (corrige bug latente da 105)."""
    from app.services import cloud_suspension

    w = link_world
    aid, agid = w['account']['id'], w['agent']['id']
    activate(w)
    _mock_agent_cloud(monkeypatch, agid, {
        str(aid): [{'platform': 'PS5', 'duid': 'cloud-duid-unified-346', 'name': 'PS5 Novo', 'cloud_ready': True}],
    })
    remote_duid = 'a1' * 32
    _mock_remote_play_discovery(monkeypatch, remote_duid, 'PS5 Novo')
    monkeypatch.setattr(cloud_suspension, 'status', lambda _cid: {'active': False, 'blocked_until': None})
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('ps5_psn_enabled',%s) "
                     "on conflict (key) do update set value=excluded.value", (Jsonb(True),))

    api, _ = admin_api('card346_unified_admin')
    created = api.post('/admin/consoles', json={
        'code': 'PS5-346-NEW', 'name': 'PS5 Novo Cadastro', 'platform_code': 'PS5',
    }).json()
    new_cid = created['id']

    # 1) Consulta Remote Play e Cloud antes de salvar agente/conta no banco.
    rp_opts = api.post(f'/admin/consoles/{new_cid}/ps5-options', json={'account_id': str(aid), 'agent_id': str(agid)})
    assert rp_opts.status_code == 200, rp_opts.text
    cloud_opts = api.post(f'/admin/consoles/{new_cid}/ps5-cloud-options', json={'account_id': str(aid), 'agent_id': str(agid)})
    assert cloud_opts.status_code == 200, cloud_opts.text
    rp_opt_id = rp_opts.json()['options'][0]['option_id']
    cloud_opt_id = cloud_opts.json()['options'][0]['option_id']

    # 2) Bug latente corrigido: confirmar vínculo Cloud isoladamente antes de salvar agente/conta retorna 409 claro.
    standalone_before = api.put(f'/admin/consoles/{new_cid}/ps5-cloud-binding', json={
        'account_id': str(aid), 'agent_id': str(agid), 'option_id': cloud_opt_id, 'confirmed': True,
    })
    assert standalone_before.status_code == 409
    assert standalone_before.json()['code'] == 'ps5_connection_save_required'

    # 3) Fluxo unificado sem checkbox explícito é rejeitado com 422 sem alterar o banco.
    unconfirmed = api.put(f'/admin/consoles/{new_cid}/connection', json={
        'method': 'remote_play_native', 'network_route': 'internet_psn',
        'agent_id': str(agid), 'psn_account_id': str(aid),
        'ps5_option_id': rp_opt_id, 'ps5_cloud_option_id': cloud_opt_id, 'ps5_cloud_confirmed': False,
    })
    assert unconfirmed.status_code == 422 and unconfirmed.json()['code'] == 'confirmation_required'

    # 4) Fluxo unificado com checkbox explícito salva Remote Play + vínculo Cloud atomicamente em 1 passo.
    saved = api.put(f'/admin/consoles/{new_cid}/connection', json={
        'method': 'remote_play_native', 'network_route': 'internet_psn',
        'agent_id': str(agid), 'psn_account_id': str(aid),
        'ps5_option_id': rp_opt_id, 'ps5_cloud_option_id': cloud_opt_id, 'ps5_cloud_confirmed': True,
    })
    assert saved.status_code == 200, saved.text
    detail = api.get(f'/admin/consoles/{new_cid}').json()
    assert detail['cloud_binding']['status'] == 'active'
    assert detail['cloud_binding']['display_name'] == 'PS5 Novo'
    assert detail['connection']['ps5_selection_id'] is not None

    # Nunca copia cloud_duid do Remote Play: identidades permanecem distintas no banco e no despacho.
    ref = SimpleNamespace(console_id=str(new_cid), platform_code='PS5')
    env = ps5_cloud.binding_for_dispatch(ref, {'capabilities': ['ps5_cloud_v1']})
    assert env is not None and env['cloud_duid'] == 'cloud-duid-unified-346'
    assert env['cloud_duid'] != remote_duid


def test_card346_owner_unified_connection_settings_proposes_remote_play_and_cloud(link_world, monkeypatch):
    """Card #346 (A): proprietário envia proposta Remote Play + proposta Cloud em um único PUT /connection-settings."""
    from app.services import cloud_suspension

    w = link_world
    owner_user = make_user('card346_owner', roles=('client',))
    cid, aid, agid = w['console']['id'], w['account']['id'], w['agent']['id']
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('ps5_psn_enabled',%s) "
                     "on conflict (key) do update set value=excluded.value", (Jsonb(True),))
        conn.execute('update consoles set owner_user_id=%s, owner_onboarding_agent_id=%s, owner_requested_psn_account_id=%s where id=%s',
                     (owner_user['id'], agid, aid, cid))
        conn.execute('update psn_accounts set owner_user_id=%s where id=%s', (owner_user['id'], aid))
    activate(w)
    _mock_agent_cloud(monkeypatch, agid, {
        str(aid): [{'platform': 'PS5', 'duid': 'cloud-duid-owner-346', 'name': 'PS5 do Dono', 'cloud_ready': True}],
    })
    _mock_remote_play_discovery(monkeypatch, 'b2' * 32, 'PS5 do Dono')
    monkeypatch.setattr(cloud_suspension, 'status', lambda _cid: {'active': False, 'blocked_until': None})

    owner_client = login(owner_user)
    terms = owner_client.get('/owner/program-terms').json()
    assert owner_client.post('/owner/self-enroll', json=enrollment_payload(terms)).status_code == 200

    rp_opts = owner_client.post(f'/owner/consoles/{cid}/ps5-options', json={'account_id': str(aid)})
    assert rp_opts.status_code == 200, rp_opts.text
    cloud_opts = owner_client.post(f'/owner/consoles/{cid}/ps5-cloud-options', json={'account_id': str(aid)})
    assert cloud_opts.status_code == 200, cloud_opts.text
    rp_opt_id = rp_opts.json()['options'][0]['option_id']
    cloud_opt_id = cloud_opts.json()['options'][0]['option_id']

    # Sem confirmação explícita -> 422.
    bad = owner_client.put(f'/owner/consoles/{cid}/connection-settings', json={
        'method': 'remote_play_native', 'network_route': 'internet_psn',
        'ps5_option_id': rp_opt_id, 'ps5_cloud_option_id': cloud_opt_id, 'ps5_cloud_confirmed': False,
    })
    assert bad.status_code == 422 and bad.json()['code'] == 'confirmation_required'

    # Com confirmação explícita -> cria proposta de conexão e proposta Cloud (aguardando aprovação).
    ok = owner_client.put(f'/owner/consoles/{cid}/connection-settings', json={
        'method': 'remote_play_native', 'network_route': 'internet_psn',
        'ps5_option_id': rp_opt_id, 'ps5_cloud_option_id': cloud_opt_id, 'ps5_cloud_confirmed': True,
    })
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body['pending'] is True
    assert body['cloud_binding']['status'] == 'proposed'
    assert body['cloud_binding']['display_name'] == 'PS5 do Dono'
    with tx() as conn:
        row = one(conn, 'select owner_pending, owner_ps5_cloud_binding_id from consoles where id=%s', (cid,))
        assert row['owner_ps5_cloud_binding_id'] is not None
        assert 'ps5_cloud_option_id' not in (row['owner_pending'] or {}).get('connection', {})
        assert 'ps5_cloud_confirmed' not in (row['owner_pending'] or {}).get('connection', {})
        b = one(conn, 'select approved_at from ps5_cloud_bindings where id=%s', (row['owner_ps5_cloud_binding_id'],))
        assert b['approved_at'] is None


def test_card346_admin_unified_save_rollback_on_cloud_or_remote_play_failure(link_world, monkeypatch):
    """Card #346 (R-A): atomicidade do salvamento unificado do admin.
    Se a parte Cloud falhar (conflito GiST, revalidação Sony negada ou console/opção de outro agente),
    a configuração Remote Play permanece intacta; e vice-versa."""
    from app.core.db import insert
    from app.services import cloud_suspension

    w = link_world
    cid1, aid, agid = w['console']['id'], w['account']['id'], w['agent']['id']
    activate(w)
    cloud_clients = {
        str(aid): [
            {'platform': 'PS5', 'duid': 'cloud-duid-conflict-346', 'name': 'PS5 Um', 'cloud_ready': True},
            {'platform': 'PS5', 'duid': 'cloud-duid-ephemeral-346', 'name': 'PS5 Dois', 'cloud_ready': True},
        ],
    }
    _mock_agent_cloud(monkeypatch, agid, cloud_clients)
    _mock_remote_play_discovery(monkeypatch, 'd1' * 32, 'PS5 Dois')
    monkeypatch.setattr(cloud_suspension, 'status', lambda _cid: {'active': False, 'blocked_until': None})
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('ps5_psn_enabled',%s) "
                     "on conflict (key) do update set value=excluded.value", (Jsonb(True),))

    api, _ = admin_api('card346_rollback_admin')

    # Vincula cloud-duid-conflict-346 ao Console 1 (hardware físico 1).
    c1_opts = api.post(f'/admin/consoles/{cid1}/ps5-cloud-options', json={'account_id': str(aid)}).json()
    c1_opt_conflict = next(o['option_id'] for o in c1_opts['options'] if o['name'] == 'PS5 Um')
    assert api.put(f'/admin/consoles/{cid1}/ps5-cloud-binding', json={
        'account_id': str(aid), 'option_id': c1_opt_conflict, 'confirmed': True,
    }).status_code == 200

    # Cria Console 2 (hardware físico diferente, unconfigured).
    c2 = api.post('/admin/consoles', json={
        'code': 'PS5-346-RB', 'name': 'PS5 Rollback', 'platform_code': 'PS5',
    }).json()
    cid2 = c2['id']

    def _c2_state():
        with tx() as conn:
            cfg = one(conn, 'select method, agent_id, psn_account_id, ps5_selection_id, ps5_cloud_binding_id, version '
                            'from console_connection_configs where console_id=%s', (cid2,))
            sel_n = one(conn, 'select count(*) n from ps5_console_selections where console_id=%s', (cid2,))['n']
            cld_n = one(conn, 'select count(*) n from ps5_cloud_bindings where console_id=%s', (cid2,))['n']
            return cfg, sel_n, cld_n

    cfg_before, sel_before, cld_before = _c2_state()
    assert cfg_before['method'] == 'unconfigured' and sel_before == 0 and cld_before == 0

    rp_opts = api.post(f'/admin/consoles/{cid2}/ps5-options', json={'account_id': str(aid), 'agent_id': str(agid)}).json()
    rp_opt_id = rp_opts['options'][0]['option_id']
    c2_cloud_opts = api.post(f'/admin/consoles/{cid2}/ps5-cloud-options', json={'account_id': str(aid), 'agent_id': str(agid)}).json()
    c2_conflict_opt = next(o['option_id'] for o in c2_cloud_opts['options'] if o['name'] == 'PS5 Um')
    c2_ephemeral_opt = next(o['option_id'] for o in c2_cloud_opts['options'] if o['name'] == 'PS5 Dois')

    # 1) Falha Cloud por conflito de constraint GiST (DUID já vinculado a outro hardware físico) -> rollback completo.
    r_conflict = api.put(f'/admin/consoles/{cid2}/connection', json={
        'method': 'remote_play_native', 'network_route': 'internet_psn',
        'agent_id': str(agid), 'psn_account_id': str(aid),
        'ps5_option_id': rp_opt_id, 'ps5_cloud_option_id': c2_conflict_opt, 'ps5_cloud_confirmed': True,
    })
    assert r_conflict.status_code == 409 and r_conflict.json()['code'] == 'ps5_cloud_binding_conflict'
    assert _c2_state() == (cfg_before, 0, 0)

    # 2) Falha Cloud por revalidação Sony negada (console desaparece na revalidação) -> rollback completo.
    saved_clients = list(cloud_clients[str(aid)])
    cloud_clients[str(aid)] = [c for c in saved_clients if c['name'] != 'PS5 Dois']
    r_denied = api.put(f'/admin/consoles/{cid2}/connection', json={
        'method': 'remote_play_native', 'network_route': 'internet_psn',
        'agent_id': str(agid), 'psn_account_id': str(aid),
        'ps5_option_id': rp_opt_id, 'ps5_cloud_option_id': c2_ephemeral_opt, 'ps5_cloud_confirmed': True,
    })
    cloud_clients[str(aid)] = saved_clients
    assert r_denied.status_code == 409 and r_denied.json()['code'] == 'ps5_cloud_option_invalid'
    assert _c2_state() == (cfg_before, 0, 0)

    # 3) Falha Cloud por opção gerada para outro console / outro agente -> rollback completo.
    with tx() as conn:
        other_agent = insert(conn, 'console_agents', {
            'name': 'agente-outro-346', 'host_name': 'other-346', 'is_simulated': False, 'status': 'online',
            'endpoint_url': 'https://agent-other.invalid', 'outbound_token_enc': security.encrypt('tok-other'),
        })
    r_other_console_opt = api.put(f'/admin/consoles/{cid2}/connection', json={
        'method': 'remote_play_native', 'network_route': 'internet_psn',
        'agent_id': str(agid), 'psn_account_id': str(aid),
        'ps5_option_id': rp_opt_id, 'ps5_cloud_option_id': c1_opt_conflict, 'ps5_cloud_confirmed': True,
    })
    assert r_other_console_opt.status_code == 409 and r_other_console_opt.json()['code'] == 'ps5_cloud_option_invalid'
    assert _c2_state() == (cfg_before, 0, 0)

    r_other_agent = api.put(f'/admin/consoles/{cid2}/connection', json={
        'method': 'remote_play_native', 'network_route': 'internet_psn',
        'agent_id': str(other_agent['id']), 'psn_account_id': str(aid),
        'ps5_option_id': rp_opt_id, 'ps5_cloud_option_id': c2_ephemeral_opt, 'ps5_cloud_confirmed': True,
    })
    assert r_other_agent.status_code == 409
    assert _c2_state() == (cfg_before, 0, 0)

    # 4) Inverso: Remote Play falha na revalidação enquanto Cloud é válido -> rollback completo, sem vínculo Cloud.
    _mock_remote_play_discovery(monkeypatch, 'e2' * 32, 'PS5 Outro')
    r_rp_fail = api.put(f'/admin/consoles/{cid2}/connection', json={
        'method': 'remote_play_native', 'network_route': 'internet_psn',
        'agent_id': str(agid), 'psn_account_id': str(aid),
        'ps5_option_id': rp_opt_id, 'ps5_cloud_option_id': c2_ephemeral_opt, 'ps5_cloud_confirmed': True,
    })
    assert r_rp_fail.status_code == 409 and r_rp_fail.json()['code'] == 'ps5_selection_invalid'
    assert _c2_state() == (cfg_before, 0, 0)


def test_card346_owner_unified_save_rollback_on_cloud_or_remote_play_failure(link_world, monkeypatch):
    """Card #346 (R-A): atomicidade do salvamento unificado do proprietário (nos dois sentidos)."""
    from app.core.db import insert
    from app.services import cloud_suspension

    w = link_world
    owner_user = make_user('card346_rb_owner', roles=('client',))
    oc1_id, aid, agid = w['console']['id'], w['account']['id'], w['agent']['id']
    with tx() as conn:
        plat = one(conn, "select id from platforms where code='PS5'")['id']
        conn.execute("insert into global_settings(key,value) values ('ps5_psn_enabled',%s) "
                     "on conflict (key) do update set value=excluded.value", (Jsonb(True),))
        conn.execute('update consoles set owner_user_id=%s, owner_onboarding_agent_id=%s, owner_requested_psn_account_id=%s where id=%s',
                     (owner_user['id'], agid, aid, oc1_id))
        conn.execute('update psn_accounts set owner_user_id=%s where id=%s', (owner_user['id'], aid))
        oc2 = insert(conn, 'consoles', {
            'code': 'PS5-ORB-2', 'name': 'Owner PS5 2', 'platform_id': plat,
            'owner_user_id': owner_user['id'], 'owner_onboarding_agent_id': agid,
            'owner_requested_psn_account_id': aid,
        })
        insert(conn, 'console_connection_configs', {'console_id': oc2['id'], 'method': 'unconfigured'})
    activate(w)
    cloud_clients = {
        str(aid): [
            {'platform': 'PS5', 'duid': 'cloud-duid-owner-rb-1', 'name': 'Owner PS5 A', 'cloud_ready': True},
            {'platform': 'PS5', 'duid': 'cloud-duid-owner-rb-2', 'name': 'Owner PS5 B', 'cloud_ready': True},
        ],
    }
    _mock_agent_cloud(monkeypatch, agid, cloud_clients)
    _mock_remote_play_discovery(monkeypatch, 'f3' * 32, 'Owner PS5 B')
    monkeypatch.setattr(cloud_suspension, 'status', lambda _cid: {'active': False, 'blocked_until': None})

    owner_client = login(owner_user)
    terms = owner_client.get('/owner/program-terms').json()
    assert owner_client.post('/owner/self-enroll', json=enrollment_payload(terms)).status_code == 200

    # Propõe cloud-duid-owner-rb-1 no oc1 (hardware físico 1).
    oc1_cloud = owner_client.post(f'/owner/consoles/{oc1_id}/ps5-cloud-options', json={'account_id': str(aid)}).json()
    oc1_opt_a = next(o['option_id'] for o in oc1_cloud['options'] if o['name'] == 'Owner PS5 A')
    assert owner_client.put(f'/owner/consoles/{oc1_id}/ps5-cloud-binding', json={
        'account_id': str(aid), 'option_id': oc1_opt_a, 'confirmed': True,
    }).status_code == 200

    oc2_rp = owner_client.post(f"/owner/consoles/{oc2['id']}/ps5-options", json={'account_id': str(aid)}).json()['options'][0]['option_id']
    oc2_cloud = owner_client.post(f"/owner/consoles/{oc2['id']}/ps5-cloud-options", json={'account_id': str(aid)}).json()
    oc2_opt_a = next(o['option_id'] for o in oc2_cloud['options'] if o['name'] == 'Owner PS5 A')
    oc2_opt_b = next(o['option_id'] for o in oc2_cloud['options'] if o['name'] == 'Owner PS5 B')

    def _oc2_clean():
        with tx() as conn:
            row = one(conn, 'select owner_pending, owner_ps5_selection_id, owner_ps5_cloud_binding_id from consoles where id=%s', (oc2['id'],))
            sel_n = one(conn, 'select count(*) n from ps5_console_selections where console_id=%s', (oc2['id'],))['n']
            cld_n = one(conn, 'select count(*) n from ps5_cloud_bindings where console_id=%s', (oc2['id'],))['n']
            return (row['owner_pending'] or {}).get('connection'), row['owner_ps5_selection_id'], row['owner_ps5_cloud_binding_id'], sel_n, cld_n

    # 1) Conflito GiST no Cloud reverte a seleção Remote Play proposta no oc2.
    owner_conflict = owner_client.put(f"/owner/consoles/{oc2['id']}/connection-settings", json={
        'method': 'remote_play_native', 'network_route': 'internet_psn',
        'ps5_option_id': oc2_rp, 'ps5_cloud_option_id': oc2_opt_a, 'ps5_cloud_confirmed': True,
    })
    assert owner_conflict.status_code == 409 and owner_conflict.json()['code'] == 'ps5_cloud_binding_conflict'
    assert _oc2_clean() == (None, None, None, 0, 0)

    # 2) Revalidação Sony Cloud negada no oc2 -> rollback completo.
    saved_clients = list(cloud_clients[str(aid)])
    cloud_clients[str(aid)] = [c for c in saved_clients if c['name'] != 'Owner PS5 B']
    owner_denied = owner_client.put(f"/owner/consoles/{oc2['id']}/connection-settings", json={
        'method': 'remote_play_native', 'network_route': 'internet_psn',
        'ps5_option_id': oc2_rp, 'ps5_cloud_option_id': oc2_opt_b, 'ps5_cloud_confirmed': True,
    })
    cloud_clients[str(aid)] = saved_clients
    assert owner_denied.status_code == 409 and owner_denied.json()['code'] == 'ps5_cloud_option_invalid'
    assert _oc2_clean() == (None, None, None, 0, 0)

    # 3) Inverso: erro na opção Remote Play impede gravação da proposta Cloud no oc2.
    owner_rp_bad = owner_client.put(f"/owner/consoles/{oc2['id']}/connection-settings", json={
        'method': 'remote_play_native', 'network_route': 'internet_psn',
        'ps5_option_id': 'token-remote-play-invalido', 'ps5_cloud_option_id': oc2_opt_b, 'ps5_cloud_confirmed': True,
    })
    assert owner_rp_bad.status_code == 409 and owner_rp_bad.json()['code'] == 'ps5_option_invalid'
    assert _oc2_clean() == (None, None, None, 0, 0)


def test_card346_r1_active_suspension_blocks_admin_unified_replace_and_remove(link_world, monkeypatch):
    """Card #346 (R-B / R1): suspensão Cloud ativa recusa substituir ou remover/invalidar vínculo Cloud
    no salvamento unificado do admin, permitindo alterações neutras que preservam o vínculo."""
    from app.services import cloud_suspension

    w = link_world
    cid, aid, agid = w['console']['id'], w['account']['id'], w['agent']['id']
    activate(w)
    _mock_agent_cloud(monkeypatch, agid, {
        str(aid): [
            {'platform': 'PS5', 'duid': 'cloud-duid-r1u-a', 'name': 'PS5 Um', 'cloud_ready': True},
            {'platform': 'PS5', 'duid': 'cloud-duid-r1u-b', 'name': 'PS5 Dois', 'cloud_ready': True},
        ],
    })
    _mock_remote_play_discovery(monkeypatch, 'c3' * 32, 'PS5 Um')
    suspension = {'active': False, 'blocked_until': None}
    monkeypatch.setattr(cloud_suspension, 'status', lambda _cid: dict(suspension))
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('ps5_psn_enabled',%s) "
                     "on conflict (key) do update set value=excluded.value", (Jsonb(True),))

    api, _ = admin_api('card346_r1_admin')

    # Setup inicial (sem suspensão): salva Remote Play + vínculo Cloud PS5 Um no fluxo unificado.
    rp_opt = api.post(f'/admin/consoles/{cid}/ps5-options', json={'account_id': str(aid), 'agent_id': str(agid)}).json()['options'][0]['option_id']
    cld_opts = api.post(f'/admin/consoles/{cid}/ps5-cloud-options', json={'account_id': str(aid), 'agent_id': str(agid)}).json()
    opt_a = next(o['option_id'] for o in cld_opts['options'] if o['name'] == 'PS5 Um')
    opt_b = next(o['option_id'] for o in cld_opts['options'] if o['name'] == 'PS5 Dois')
    assert api.put(f'/admin/consoles/{cid}/connection', json={
        'method': 'remote_play_native', 'network_route': 'internet_psn',
        'agent_id': str(agid), 'psn_account_id': str(aid),
        'ps5_option_id': rp_opt, 'ps5_cloud_option_id': opt_a, 'ps5_cloud_confirmed': True,
    }).status_code == 200

    with tx() as conn:
        orig_cfg = one(conn, 'select method, agent_id, psn_account_id, ps5_selection_id, ps5_cloud_binding_id from console_connection_configs where console_id=%s', (cid,))

    # Ativa suspensão Cloud no agente.
    suspension.update({'active': True, 'blocked_until': '2026-12-15T12:00:00+00:00'})

    # 1) Admin tentando SUBSTITUIR vínculo Cloud no fluxo unificado -> 409 cloud_suspension_active.
    rep_admin = api.put(f'/admin/consoles/{cid}/connection', json={
        'method': 'remote_play_native', 'network_route': 'internet_psn',
        'agent_id': str(agid), 'psn_account_id': str(aid),
        'ps5_selection_id': str(orig_cfg['ps5_selection_id']),
        'ps5_cloud_option_id': opt_b, 'ps5_cloud_confirmed': True,
    })
    assert rep_admin.status_code == 409 and rep_admin.json()['code'] == 'cloud_suspension_active'

    # 2) Admin tentando REMOVER/invalidar vínculo Cloud via method='unconfigured' (Desativar/Desvincular) -> 409.
    rem_admin = api.put(f'/admin/consoles/{cid}/connection', json={
        'method': 'unconfigured', 'agent_id': str(agid), 'reason': 'Tentativa de contornar suspensao',
    })
    assert rem_admin.status_code == 409 and rem_admin.json()['code'] == 'cloud_suspension_active'

    # Estado do admin continua intacto.
    with tx() as conn:
        cur_cfg = one(conn, 'select method, agent_id, psn_account_id, ps5_selection_id, ps5_cloud_binding_id from console_connection_configs where console_id=%s', (cid,))
        assert cur_cfg == orig_cfg

    # 3) Admin fazendo alteração neutra (sem trocar conta/agente/Cloud) continua liberado.
    neutral_admin = api.put(f'/admin/consoles/{cid}/connection', json={
        'method': 'remote_play_native', 'network_route': 'internet_psn',
        'agent_id': str(agid), 'psn_account_id': str(aid),
        'ps5_selection_id': str(orig_cfg['ps5_selection_id']),
        'keep_awake_minutes': 30,
    })
    assert neutral_admin.status_code == 200, neutral_admin.text


def test_card346_r1_active_suspension_blocks_owner_unified_replace_and_remove(link_world, monkeypatch):
    """Card #346 (R-B / R1): suspensão Cloud ativa recusa substituir ou remover (troca para LAN)
    vínculo Cloud no salvamento unificado do proprietário."""
    from app.services import cloud_suspension

    w = link_world
    owner_user = make_user('card346_r1_owner', roles=('client',))
    cid, aid, agid = w['console']['id'], w['account']['id'], w['agent']['id']
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('ps5_psn_enabled',%s) "
                     "on conflict (key) do update set value=excluded.value", (Jsonb(True),))
        conn.execute('update consoles set owner_user_id=%s, owner_onboarding_agent_id=%s, owner_requested_psn_account_id=%s where id=%s',
                     (owner_user['id'], agid, aid, cid))
        conn.execute('update psn_accounts set owner_user_id=%s where id=%s', (owner_user['id'], aid))
    activate(w)
    _mock_agent_cloud(monkeypatch, agid, {
        str(aid): [
            {'platform': 'PS5', 'duid': 'cloud-duid-or1-a', 'name': 'Owner PS5 Um', 'cloud_ready': True},
            {'platform': 'PS5', 'duid': 'cloud-duid-or1-b', 'name': 'Owner PS5 Dois', 'cloud_ready': True},
        ],
    })
    _mock_remote_play_discovery(monkeypatch, 'c4' * 32, 'Owner PS5 Um')
    suspension = {'active': False, 'blocked_until': None}
    monkeypatch.setattr(cloud_suspension, 'status', lambda _cid: dict(suspension))

    owner_client = login(owner_user)
    terms = owner_client.get('/owner/program-terms').json()
    assert owner_client.post('/owner/self-enroll', json=enrollment_payload(terms)).status_code == 200

    # Vínculo inicial sem suspensão.
    o_rp = owner_client.post(f'/owner/consoles/{cid}/ps5-options', json={'account_id': str(aid)}).json()['options'][0]['option_id']
    o_cld = owner_client.post(f'/owner/consoles/{cid}/ps5-cloud-options', json={'account_id': str(aid)}).json()
    o_opt_a = next(o['option_id'] for o in o_cld['options'] if o['name'] == 'Owner PS5 Um')
    o_opt_b = next(o['option_id'] for o in o_cld['options'] if o['name'] == 'Owner PS5 Dois')
    assert owner_client.put(f'/owner/consoles/{cid}/connection-settings', json={
        'method': 'remote_play_native', 'network_route': 'internet_psn',
        'ps5_option_id': o_rp, 'ps5_cloud_option_id': o_opt_a, 'ps5_cloud_confirmed': True,
    }).status_code == 200

    with tx() as conn:
        owner_before = one(conn, 'select owner_pending, owner_ps5_cloud_binding_id from consoles where id=%s', (cid,))

    # Ativa suspensão Cloud no agente.
    suspension.update({'active': True, 'blocked_until': '2026-12-15T12:00:00+00:00'})

    # 1) Proprietário tentando SUBSTITUIR vínculo Cloud no fluxo unificado -> 409 cloud_suspension_active.
    rep_owner = owner_client.put(f'/owner/consoles/{cid}/connection-settings', json={
        'method': 'remote_play_native', 'network_route': 'internet_psn',
        'ps5_selection_id': owner_before['owner_pending']['connection']['ps5_selection_id'],
        'ps5_cloud_option_id': o_opt_b, 'ps5_cloud_confirmed': True,
    })
    assert rep_owner.status_code == 409 and rep_owner.json()['code'] == 'cloud_suspension_active'

    # 2) Proprietário tentando mudar para LAN (que removeria o vínculo Cloud) -> 409 cloud_suspension_active.
    lan_owner = owner_client.put(f'/owner/consoles/{cid}/connection-settings', json={
        'method': 'remote_play_native', 'network_route': 'lan',
        'internal_host': '192.168.1.50', 'console_identifier': 'PS5-LAN-R1',
    })
    assert lan_owner.status_code == 409 and lan_owner.json()['code'] == 'cloud_suspension_active'

    # Estado do proprietário permanece intacto.
    with tx() as conn:
        owner_after = one(conn, 'select owner_pending, owner_ps5_cloud_binding_id from consoles where id=%s', (cid,))
        assert owner_after == owner_before


def test_card356_new_console_unified_save_publishes_without_reasking_and_standalone_preserves_validation(link_world, monkeypatch):
    """Card #356:
    1) Console PS5 recriado do zero nasce com cloud_binding.psapp_ready=False; consultando Remote Play + Cloud
       e salvando no PUT unificado, o vínculo Cloud fica ativo e publicar NÃO pede vínculo de novo.
    2) Se o vínculo Cloud realmente faltou após validar os testes, publicar bloqueia com ps5_cloud_binding_required,
       e confirmar via PUT /ps5-cloud-binding libera a publicação SEM apagar validated_at.
    """
    from datetime import timedelta
    from app.core import timeutil
    from app.core.db import insert
    from app.services import cloud_suspension, psapp_flow

    w = link_world
    aid, agid = w['account']['id'], w['agent']['id']
    activate(w)
    monkeypatch.setattr(psapp_flow, '_send', lambda *_a, **_k: {'result': 'success', 'codes': ['PPSA35601']})
    monkeypatch.setattr(psapp_flow, '_transport', lambda *_a, **_k: ('https://agent.invalid', 'synthetic-token'))
    _mock_agent_cloud(monkeypatch, agid, {
        str(aid): [
            {'platform': 'PS5', 'duid': 'cloud-duid-356-unified', 'name': 'PS5-TDF-0001', 'cloud_ready': True},
            {'platform': 'PS5', 'duid': 'cloud-duid-356-late', 'name': 'PS5-TDF-0002', 'cloud_ready': True},
        ],
    })
    _mock_remote_play_discovery(monkeypatch, 'e5' * 32, 'PS5-TDF-0001')
    monkeypatch.setattr(cloud_suspension, 'status', lambda _cid: {'active': False, 'blocked_until': None})
    with tx() as conn:
        for key in ('ps5_psn_enabled', 'psapp_link_enabled'):
            conn.execute("insert into global_settings(key,value) values (%s,%s) "
                         "on conflict (key) do update set value=excluded.value", (key, Jsonb(True)))
        game = one(conn, "select id from games where status='published' and deleted_at is null limit 1")

    api, admin_user = admin_api('card356_publish_admin')

    def _make_publishable_except_cloud(cid, selection_id):
        now = timeutil.now()
        with tx() as conn:
            conn.execute('''update console_connection_configs
                            set connection_status='online', video_validated_at=%s, audio_validated_at=%s,
                                control_validated_at=%s, heartbeat_validated_at=%s, validated_at=%s, validated_by=%s
                            where console_id=%s''',
                         (now, now, now, now, now, admin_user['id'], cid))
            conn.execute("update consoles set status='online' where id=%s", (cid,))
            insert(conn, 'console_game_assignments', {
                'console_id': cid, 'game_id': game['id'], 'status': 'active',
                'starts_at': now - timedelta(hours=1), 'ends_at': now + timedelta(days=2),
            })
            insert(conn, 'game_launch_scripts', {
                'console_id': cid, 'game_id': game['id'], 'title_id': 'PPSA35601',
                'title_name': 'Jogo 356', 'detection_approved_at': now, 'detection_approved_by': admin_user['id'],
            })
            sel = one(conn, 'select revision from ps5_console_selections where id=%s', (selection_id,))
            link = one(conn, 'select revision from psapp_links where psn_account_id=%s', (aid,))
            insert(conn, 'psapp_inventory_snapshots', {
                'console_id': cid, 'psn_account_id': aid, 'selection_id': selection_id,
                'selection_revision': sel['revision'], 'link_revision': link['revision'],
                'result': 'success', 'codes': ['PPSA35601'],
            })

    # --- Fluxo 1: console novo com salvamento unificado (passo único) ---
    c1 = api.post('/admin/consoles', json={
        'code': 'PS5-356-UNI', 'name': 'PS5-TDF-0001', 'platform_code': 'PS5',
    }).json()
    cid1 = c1['id']
    initial = api.get(f'/admin/consoles/{cid1}').json()
    assert initial['cloud_binding']['psapp_ready'] is False

    # Card #359: confirmar só o Cloud não pode deixar a PSN sem seleção Remote Play.
    # Salvar apenas agente/conta continua permitido, mas não completa o vínculo.
    partial1 = api.put(f'/admin/consoles/{cid1}/connection', json={
        'method': 'remote_play_native', 'network_route': 'internet_psn',
        'agent_id': str(agid), 'psn_account_id': str(aid),
    })
    assert partial1.status_code == 200, partial1.text
    rp1 = api.post(f'/admin/consoles/{cid1}/ps5-options', json={'account_id': str(aid), 'agent_id': str(agid)}).json()
    cld1 = api.post(f'/admin/consoles/{cid1}/ps5-cloud-options', json={'account_id': str(aid), 'agent_id': str(agid)}).json()
    rp_opt1 = rp1['options'][0]['option_id']
    cld_opt1 = next(o['option_id'] for o in cld1['options'] if o['name'] == 'PS5-TDF-0001')
    cloud_only = api.put(f'/admin/consoles/{cid1}/ps5-cloud-binding', json={
        'account_id': str(aid), 'agent_id': str(agid), 'option_id': cld_opt1, 'confirmed': True,
    })
    assert cloud_only.status_code == 409, cloud_only.text
    assert cloud_only.json()['code'] == 'ps5_selection_required'

    saved1 = api.put(f'/admin/consoles/{cid1}/connection', json={
        'method': 'remote_play_native', 'network_route': 'internet_psn',
        'agent_id': str(agid), 'psn_account_id': str(aid),
        'ps5_option_id': rp_opt1, 'ps5_cloud_option_id': cld_opt1, 'ps5_cloud_confirmed': True,
    })
    assert saved1.status_code == 200, saved1.text
    detail1 = saved1.json()
    assert detail1['cloud_binding']['status'] == 'active'
    assert detail1['cloud_binding']['display_name'] == 'PS5-TDF-0001'

    _make_publishable_except_cloud(cid1, detail1['connection']['ps5_selection_id'])
    pub1 = api.post(f'/admin/consoles/{cid1}/publish')
    assert pub1.status_code == 200, pub1.text
    assert pub1.json()['is_published'] is True

    # --- Fluxo 2: se faltou vínculo Cloud de fato, publicar bloqueia e confirmar isolado preserva validated_at ---
    _mock_remote_play_discovery(monkeypatch, 'f6' * 32, 'PS5-TDF-0002')
    c2 = api.post('/admin/consoles', json={
        'code': 'PS5-356-LATE', 'name': 'PS5-TDF-0002', 'platform_code': 'PS5',
    }).json()
    cid2 = c2['id']
    rp2 = api.post(f'/admin/consoles/{cid2}/ps5-options', json={'account_id': str(aid), 'agent_id': str(agid)}).json()
    saved2 = api.put(f'/admin/consoles/{cid2}/connection', json={
        'method': 'remote_play_native', 'network_route': 'internet_psn',
        'agent_id': str(agid), 'psn_account_id': str(aid),
        'ps5_option_id': rp2['options'][0]['option_id'],
    })
    assert saved2.status_code == 200, saved2.text
    detail2 = saved2.json()
    assert detail2['cloud_binding']['status'] == 'missing'

    _make_publishable_except_cloud(cid2, detail2['connection']['ps5_selection_id'])
    blocked = api.post(f'/admin/consoles/{cid2}/publish')
    assert blocked.status_code == 409 and blocked.json()['code'] == 'ps5_cloud_binding_required'

    cld2 = api.post(f'/admin/consoles/{cid2}/ps5-cloud-options', json={'account_id': str(aid), 'agent_id': str(agid)}).json()
    cld_opt2 = next(o['option_id'] for o in cld2['options'] if o['name'] == 'PS5-TDF-0002')
    bound2 = api.put(f'/admin/consoles/{cid2}/ps5-cloud-binding', json={
        'account_id': str(aid), 'agent_id': str(agid), 'option_id': cld_opt2, 'confirmed': True,
    })
    assert bound2.status_code == 200, bound2.text
    assert bound2.json()['status'] == 'active'

    # Publicação funciona imediatamente sem refazer testes.
    pub2 = api.post(f'/admin/consoles/{cid2}/publish')
    assert pub2.status_code == 200, pub2.text
    assert pub2.json()['is_published'] is True


def test_card356_cloud_options_without_active_psapp_returns_409_and_does_not_call_agent(link_world, monkeypatch):
    """Negativo: console novo ou conta sem PS App ativo falha em ps5-cloud-options com 409 psapp_link_required, sem chamar agente."""
    from app.services import ps5_cloud_discovery

    w = link_world
    aid, agid = w['account']['id'], w['agent']['id']
    agent_calls = []
    monkeypatch.setattr(ps5_cloud_discovery, '_agent_request', lambda *a, **k: agent_calls.append((a, k)))

    api, _ = admin_api('card356_no_psapp_admin')
    created = api.post('/admin/consoles', json={
        'code': 'PS5-356-NOPSAPP', 'name': 'PS5 Sem PSApp', 'platform_code': 'PS5',
    }).json()
    cid = created['id']

    # 1) Conta PSN vinculada, mas sem nenhum psapp_links -> 409 psapp_link_required, 0 chamadas ao agente.
    r1 = api.post(f'/admin/consoles/{cid}/ps5-cloud-options', json={'account_id': str(aid), 'agent_id': str(agid)})
    assert r1.status_code == 409
    assert r1.json()['code'] == 'psapp_link_required'
    assert agent_calls == []

    # 2) Conta PSN com psapp_links revogado -> continua 409 psapp_link_required, 0 chamadas ao agente.
    activate(w)
    with tx() as conn:
        conn.execute("update psapp_links set state='revoked', vault_ref=null, revoked_at=clock_timestamp(), revision=revision+1 where psn_account_id=%s", (aid,))
    r2 = api.post(f'/admin/consoles/{cid}/ps5-cloud-options', json={'account_id': str(aid), 'agent_id': str(agid)})
    assert r2.status_code == 409
    assert r2.json()['code'] == 'psapp_link_required'
    assert agent_calls == []


def test_card356_apply_approved_cloud_binding_only_if_changed_preserves_validation_and_isolates_context(link_world, monkeypatch):
    """Card #356: caminho only_if_changed promove vínculo Cloud aprovado preservando validated_at,
    e apply_approved_cloud_binding nunca vincula proposta não aprovada nem console/conta diferente."""
    from app.core import timeutil
    from app.services import cloud_suspension, connection_config, ps5_selection, psapp_flow

    w = link_world
    owner_user = make_user('card356_oic_owner', roles=('client',))
    cid, aid, agid = w['console']['id'], w['account']['id'], w['agent']['id']
    validated_at = timeutil.now()
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('ps5_psn_enabled',%s) "
                     "on conflict (key) do update set value=excluded.value", (Jsonb(True),))
        conn.execute('update psn_accounts set owner_user_id=%s where id=%s', (owner_user['id'], aid))
        conn.execute('''update consoles
                        set owner_user_id=%s, owner_onboarding_agent_id=%s,
                            owner_requested_psn_account_id=%s, owner_approved_at=%s, owner_review_status='approved'
                        where id=%s''',
                     (owner_user['id'], agid, aid, validated_at, cid))
    activate(w)
    monkeypatch.setattr(psapp_flow, '_send', lambda *_a, **_k: {'result': 'success', 'codes': []})
    monkeypatch.setattr(psapp_flow, '_transport', lambda *_a, **_k: ('https://agent.invalid', 'synthetic-token'))
    _mock_agent_cloud(monkeypatch, agid, {
        str(aid): [{'platform': 'PS5', 'duid': 'cloud-duid-356-oic', 'name': 'PS5 OIC', 'cloud_ready': True}],
    })
    _mock_remote_play_discovery(monkeypatch, 'd7' * 32, 'PS5 OIC')
    monkeypatch.setattr(cloud_suspension, 'status', lambda _cid: {'active': False, 'blocked_until': None})

    owner_client = login(owner_user)
    terms = owner_client.get('/owner/program-terms').json()
    assert owner_client.post('/owner/self-enroll', json=enrollment_payload(terms)).status_code == 200

    # Configura conexão já aplicada e validada no console, sem vínculo Cloud ativo ainda.
    with tx() as conn:
        sel = ps5_selection.persist_resolved_selection('d7' * 32, cid, aid, display_name='PS5 OIC',
                                                       destination='configuration', conn=conn)
        conn.execute('''update console_connection_configs
                        set method='remote_play_native', network_route='internet_psn',
                            agent_id=%s, psn_account_id=%s, ps5_selection_id=%s,
                            resolution='720p', fps=30, codec='h264', bitrate_kbps=6000,
                            standby_after_session=true, keep_awake_minutes=15,
                            connection_status='online',
                            video_validated_at=%s, audio_validated_at=%s,
                            control_validated_at=%s, heartbeat_validated_at=%s,
                            validated_at=%s, validated_by=%s
                        where console_id=%s''',
                     (agid, aid, sel['selection_id'], validated_at, validated_at, validated_at,
                      validated_at, validated_at, owner_user['id'], cid))

    # Proprietário propõe vínculo Cloud (approved_at=NULL).
    cld = owner_client.post(f'/owner/consoles/{cid}/ps5-cloud-options', json={'account_id': str(aid)}).json()
    opt_id = cld['options'][0]['option_id']
    assert owner_client.put(f'/owner/consoles/{cid}/ps5-cloud-binding', json={
        'account_id': str(aid), 'option_id': opt_id, 'confirmed': True,
    }).status_code == 200

    # 1) Proposta ainda NÃO aprovada -> apply_approved_cloud_binding NÃO promove.
    with tx() as conn:
        ps5_cloud.apply_approved_cloud_binding(conn, cid)
        cfg_unapproved = one(conn, 'select ps5_cloud_binding_id from console_connection_configs where console_id=%s', (cid,))
        assert cfg_unapproved['ps5_cloud_binding_id'] is None

    # 2) Aprova o vínculo (sem promover ainda na config, simulando estado approved_pending_apply)
    # e cria outro console na mesma base para testar isolamento entre consoles.
    admin_client, admin_user = admin_api('card356_oic_admin')
    other_console = admin_client.post('/admin/consoles', json={
        'code': 'PS5-356-ISO', 'name': 'PS5 Outro Console', 'platform_code': 'PS5',
    }).json()
    other_cid = other_console['id']
    with tx() as conn:
        binding_id = one(conn, 'select owner_ps5_cloud_binding_id from consoles where id=%s', (cid,))['owner_ps5_cloud_binding_id']
        conn.execute('update ps5_cloud_bindings set approved_by=%s, approved_at=clock_timestamp() where id=%s',
                     (admin_user['id'], binding_id))
        conn.execute("update consoles set owner_review_status='approved', owner_pending='{}'::jsonb where id=%s", (cid,))
        # Isolamento entre consoles: aplicar em outro console não vincula nada nele.
        ps5_cloud.apply_approved_cloud_binding(conn, other_cid)
        other_cfg = one(conn, 'select ps5_cloud_binding_id from console_connection_configs where console_id=%s', (other_cid,))
        assert other_cfg['ps5_cloud_binding_id'] is None
        cfg_before = one(conn, 'select * from console_connection_configs where console_id=%s', (cid,))
        assert cfg_before['ps5_cloud_binding_id'] is None
        assert cfg_before['validated_at'] is not None

    # 3) Caminho real only_if_changed=True em apply_connection promove vínculo Cloud aprovado preservando validated_at.
    principal = SimpleNamespace(user_id=owner_user['id'])
    payload_data = {k: cfg_before[k] for k in connection_config.ConnectionIn.model_fields if k in cfg_before and k != 'reason'}
    payload_data['expected_version'] = cfg_before['version']
    body = connection_config.ConnectionIn(**payload_data)
    res = connection_config.apply_connection(cid, body, principal, owner_user_id=owner_user['id'],
                                             approved_proposal=None, only_if_changed=True)
    assert res == {'ok': True, 'applied': False}

    with tx() as conn:
        cfg_after = one(conn, 'select ps5_cloud_binding_id, validated_at, version from console_connection_configs where console_id=%s', (cid,))
        assert str(cfg_after['ps5_cloud_binding_id']) == str(binding_id)
        assert cfg_after['validated_at'] == cfg_before['validated_at']
        assert cfg_after['version'] == cfg_before['version']
        assert ps5_cloud.cloud_binding_summary(conn, cid)['status'] == 'active'

    # 4) Isolamento entre contas: console B tem vínculo Cloud aprovado na conta `aid`, mas cfg.psn_account_id ainda é NULL (outra conta) -> NÃO promove.
    _mock_agent_cloud(monkeypatch, agid, {
        str(aid): [{'platform': 'PS5', 'duid': 'cloud-duid-356-diffacc', 'name': 'PS5 Outra Conta', 'cloud_ready': True}],
    })
    with tx() as conn:
        conn.execute('''update consoles
                        set owner_user_id=%s, owner_onboarding_agent_id=%s,
                            owner_requested_psn_account_id=%s, owner_approved_at=%s, owner_review_status='approved'
                        where id=%s''',
                     (owner_user['id'], agid, aid, validated_at, other_cid))
    cld_other = owner_client.post(f'/owner/consoles/{other_cid}/ps5-cloud-options', json={'account_id': str(aid)}).json()
    assert owner_client.put(f'/owner/consoles/{other_cid}/ps5-cloud-binding', json={
        'account_id': str(aid), 'option_id': cld_other['options'][0]['option_id'], 'confirmed': True,
    }).status_code == 200
    with tx() as conn:
        other_bid = one(conn, 'select owner_ps5_cloud_binding_id from consoles where id=%s', (other_cid,))['owner_ps5_cloud_binding_id']
        conn.execute('update ps5_cloud_bindings set approved_by=%s, approved_at=clock_timestamp() where id=%s',
                     (admin_user['id'], other_bid))
        # cfg.psn_account_id de other_cid é NULL (diferente de b.psn_account_id=aid) -> apply_approved_cloud_binding NÃO promove.
        ps5_cloud.apply_approved_cloud_binding(conn, other_cid)
        other_cfg_after = one(conn, 'select ps5_cloud_binding_id from console_connection_configs where console_id=%s', (other_cid,))
        assert other_cfg_after['ps5_cloud_binding_id'] is None


def _card525_saved_without_cloud(w, monkeypatch, cloud_name='PS5 do Dono'):
    """Proprietário com o PS5 salvo na conexão e sem vínculo Cloud, num console ainda não aprovado."""
    from app.services import cloud_suspension

    owner_user = make_user('card525_owner', roles=('client',))
    cid, aid, agid = w['console']['id'], w['account']['id'], w['agent']['id']
    with tx() as conn:
        for key in ('ps5_psn_enabled', 'psapp_link_enabled'):
            conn.execute("insert into global_settings(key,value) values (%s,%s) "
                         "on conflict (key) do update set value=excluded.value", (key, Jsonb(True)))
        conn.execute('update consoles set owner_user_id=%s, owner_onboarding_agent_id=%s, owner_requested_psn_account_id=%s, '
                     'is_published=false where id=%s', (owner_user['id'], agid, aid, cid))
        conn.execute('update psn_accounts set owner_user_id=%s where id=%s', (owner_user['id'], aid))
    activate(w)
    _mock_agent_cloud(monkeypatch, agid, {
        str(aid): [{'platform': 'PS5', 'duid': 'cloud-duid-owner-525', 'name': cloud_name, 'cloud_ready': True}],
    })
    _mock_remote_play_discovery(monkeypatch, 'c3' * 32, 'PS5 do Dono')
    monkeypatch.setattr(cloud_suspension, 'status', lambda _cid: {'active': False, 'blocked_until': None})

    client = login(owner_user)
    terms = client.get('/owner/program-terms').json()
    assert client.post('/owner/self-enroll', json=enrollment_payload(terms)).status_code == 200
    rp = client.post(f'/owner/consoles/{cid}/ps5-options', json={'account_id': str(aid)}).json()['options'][0]
    saved = client.put(f'/owner/consoles/{cid}/connection-settings', json={
        'method': 'remote_play_native', 'network_route': 'internet_psn', 'ps5_option_id': rp['option_id'],
    })
    assert saved.status_code == 200, saved.text
    assert client.get(f'/owner/consoles/{cid}/connection-settings').json()['cloud_binding']['status'] == 'missing'
    return client, cid


def _card525_state(cid):
    with tx() as conn:
        return one(conn, '''select owner_review_status status,
            (select count(*) from ps5_cloud_bindings b where b.console_id=consoles.id) bindings
            from consoles where id=%s''', (cid,))


def _card525_approve_first(cid):
    with tx() as conn:
        conn.execute("update consoles set owner_review_status='approved', owner_approved_at=clock_timestamp() where id=%s", (cid,))


@pytest.mark.parametrize('cloud_name,expected', [('PS5 do Dono', 'proposed'), ('PS5 de Outro Lugar', 'missing')])
def test_card525_cloud_sync_binds_saved_console_only_when_it_really_matches(link_world, monkeypatch, cloud_name, expected):
    """Card 525: antes da primeira aprovação, o vínculo Cloud que faltou é completado sozinho."""
    owner_client, cid = _card525_saved_without_cloud(link_world, monkeypatch, cloud_name)
    other = make_user('card525_other', roles=('client',))
    other_client = login(other)
    terms = other_client.get('/owner/program-terms').json()
    assert other_client.post('/owner/self-enroll', json=enrollment_payload(terms)).status_code == 200

    assert other_client.post(f'/owner/consoles/{cid}/ps5-cloud-sync').status_code == 404
    synced = owner_client.post(f'/owner/consoles/{cid}/ps5-cloud-sync')
    assert synced.status_code == 200, synced.text
    assert synced.json()['status'] == expected

    if expected == 'proposed':
        with tx() as conn:
            log_row = one(conn, "select details from audit_logs where action='owner.cloud_binding_proposed' order by id desc limit 1")
        assert log_row['details']['trigger'] == 'automatic'
        # Vínculo retirado de propósito pelo proprietário não volta sozinho.
        removed = owner_client.delete(f'/owner/consoles/{cid}/ps5-cloud-binding',
                                      json={'reason': 'Retirado pelo proprietário'})
        assert removed.status_code == 200, removed.text
        assert owner_client.post(f'/owner/consoles/{cid}/ps5-cloud-sync').json()['status'] == 'missing'


def test_card525_approved_console_only_changes_with_explicit_confirmation(link_world, monkeypatch):
    owner_client, cid = _card525_saved_without_cloud(link_world, monkeypatch)
    _card525_approve_first(cid)

    auto = owner_client.post(f'/owner/consoles/{cid}/ps5-cloud-sync')
    assert auto.status_code == 200 and auto.json()['status'] == 'missing', auto.text
    assert _card525_state(cid) == {'status': 'approved', 'bindings': 0}

    confirmed = owner_client.post(f'/owner/consoles/{cid}/ps5-cloud-sync', json={'confirm': True})
    assert confirmed.status_code == 200 and confirmed.json()['status'] == 'proposed', confirmed.text
    assert _card525_state(cid) == {'status': 'changes_pending', 'bindings': 1}
    with tx() as conn:
        log_row = one(conn, "select details from audit_logs where action='owner.cloud_binding_proposed' order by id desc limit 1")
    assert log_row['details']['trigger'] == 'explicit'

    # A alteração criada pelo clique segue o fluxo normal: o dono envia e a equipe aprova, sem 409.
    with tx() as conn:
        conn.execute("update psn_accounts set status='linked', sony_tested_at=clock_timestamp() where id=%s",
                     (link_world['account']['id'],))
        conn.execute('''insert into owner_console_rates(console_id, min_minutes, max_minutes, rate_unit, rate_cents)
                        values (%s,10,60,'minute',100) on conflict (console_id) do nothing''', (cid,))
    assert owner_client.get(f'/owner/consoles/{cid}/review').json()['missing'] == []
    sent = owner_client.post(f'/owner/consoles/{cid}/submit')
    assert sent.status_code == 200, sent.text
    admin, _ = admin_api('card525_chefe')
    approved = admin.post(f'/admin/owner-reviews/{cid}/approve', json={'notes': 'ok'})
    assert approved.status_code == 200, approved.text
    assert _card525_state(cid)['status'] == 'approved'
    binding = owner_client.get(f'/owner/consoles/{cid}/connection-settings').json()['cloud_binding']
    assert binding['status'] in ('active', 'approved_pending_apply')


def test_card525_sync_never_undoes_a_submission_made_during_the_sony_query(link_world, monkeypatch):
    owner_client, cid = _card525_saved_without_cloud(link_world, monkeypatch)
    real = ps5_cloud_discovery.discover_cloud_options

    def submit_while_querying(*args, **kwargs):
        result = real(*args, **kwargs)
        with tx() as conn:
            conn.execute("update consoles set owner_review_status='submitted' where id=%s", (cid,))
        return result

    monkeypatch.setattr(ps5_cloud_discovery, 'discover_cloud_options', submit_while_querying)
    synced = owner_client.post(f'/owner/consoles/{cid}/ps5-cloud-sync')
    assert synced.status_code == 200 and synced.json()['status'] == 'missing', synced.text
    assert _card525_state(cid) == {'status': 'submitted', 'bindings': 0}


def test_card525_sync_writes_nothing_while_the_requirement_is_off(link_world, monkeypatch):
    owner_client, cid = _card525_saved_without_cloud(link_world, monkeypatch)
    with tx() as conn:
        conn.execute("update global_settings set value=%s where key='psapp_link_enabled'", (Jsonb(False),))
    before = _card525_state(cid)
    for body in (None, {'confirm': True}):
        assert owner_client.post(f'/owner/consoles/{cid}/ps5-cloud-sync', json=body).json()['status'] == 'missing'
    assert _card525_state(cid) == before


def test_card525_automatic_sync_queries_sony_at_most_once_a_minute(link_world, monkeypatch):
    owner_client, cid = _card525_saved_without_cloud(link_world, monkeypatch, 'PS5 de Outro Lugar')
    calls = []
    real = ps5_cloud_discovery.discover_cloud_options
    monkeypatch.setattr(ps5_cloud_discovery, 'discover_cloud_options',
                        lambda *a, **k: calls.append(1) or real(*a, **k))
    for _ in range(3):
        assert owner_client.post(f'/owner/consoles/{cid}/ps5-cloud-sync').status_code == 200
    assert len(calls) == 1
