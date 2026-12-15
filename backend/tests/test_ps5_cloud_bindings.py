"""Card #337: integração PostgreSQL do vínculo Cloud PS5 (admin, proprietário, recriação, D4 e D6)."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import psycopg
import pytest
from psycopg.types.json import Jsonb

from app.core import security
from app.core.db import one, tx
from app.core.errors import AppError
from app.services import ps5_cloud, ps5_cloud_discovery, ps5_selection, psapp_flow, psapp_inventory, psapp_link
from conftest import admin_api, enrollment_payload, login, make_user
from test_psapp_link_data import activate, link_world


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
