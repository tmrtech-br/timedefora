"""Card #337: testes unitários do backend para vínculo Cloud PS5 (sem Sony real)."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.core import security
from app.core.errors import AppError
from app.services import cloud_suspension, ps5_cloud, ps5_cloud_discovery, psapp_inventory


@pytest.mark.parametrize('route,proposed,selected,blocked', [
    ('internet_psn', None, False, True),
    ('lan', 'internet_psn', False, True),
    ('internet_psn', None, True, False),
    ('lan', None, False, False),
])
def test_card359_cloud_requires_actual_remote_selection(monkeypatch, route, proposed, selected, blocked):
    lookup = Mock(return_value={'network_route': route, 'proposed_route': proposed, 'selected': selected})
    monkeypatch.setattr(ps5_cloud, 'one', lookup)
    if blocked:
        with pytest.raises(AppError) as error:
            ps5_cloud._require_remote_selection(object(), 'console', 'account')
        assert error.value.code == 'ps5_selection_required'
    else:
        ps5_cloud._require_remote_selection(object(), 'console', 'account')
    sql = lookup.call_args.args[1]
    for invariant in ('s.invalidated_at is null', 's.physical_device_id=c.physical_device_id',
                      's.owner_user_id is not distinct from c.owner_user_id', 's.psn_account_id=%s'):
        assert invariant in sql


def test_migration_105_structure_and_security_invariants():
    path = Path(__file__).resolve().parents[1] / 'migrations' / '105_ps5_cloud_bindings.sql'
    sql = path.read_text(encoding='utf-8').lower()
    assert 'create table if not exists public.ps5_cloud_bindings' in sql
    assert 'enable row level security' in sql
    assert 'revoke all on public.ps5_cloud_bindings from public' in sql
    assert 'exclude using gist (cloud_duid_hmac with =, physical_device_id with <>)' in sql
    assert 'approved_at is not null' in sql
    assert 'ps5_cloud_binding_id' in sql
    assert 'owner_ps5_cloud_binding_id' in sql
    # Sem audit_row_change na tabela privada (nunca copia cipher/HMAC para logs).
    assert 'audit_row_change' not in sql or 'sem audit_row_change' in sql


def test_safe_name_blocks_identifiers_and_hex_leaks():
    account = {'id': 'acc-1', 'account_id': '1234567890'}
    clients = [{'duid': 'cloud-duid-secret-xyz'}]
    assert ps5_cloud_discovery._safe_name('PS5 da Sala', account, clients) == 'PS5 da Sala'
    assert ps5_cloud_discovery._safe_name('Meu cloud-duid-secret-xyz', account, clients) == 'PS5'
    assert ps5_cloud_discovery._safe_name('Conta 1234567890', account, clients) == 'PS5'
    assert ps5_cloud_discovery._safe_name('a' * 16, account, clients) == 'PS5'
    assert ps5_cloud_discovery._safe_name('PS5\x00evil', account, clients) == 'PS5'


def test_discover_cloud_options_blocks_duplicate_names_and_marks_previous_hardware(monkeypatch):
    cid, pid, aid, agid, vref = (uuid4() for _ in range(5))
    console = {
        'id': cid, 'owner_user_id': None, 'physical_device_id': pid, 'platform_code': 'PS5',
        'agent_id': agid, 'requested_account': None, 'configured_account': aid,
        'owner_approved_at': None, 'owner_review_status': None,
    }
    account = {
        'id': aid, 'owner_user_id': None, 'agent_id': agid, 'status': 'linked',
        'account_id': '987654321', 'agent_action': None,
    }
    link = {
        'psn_account_id': aid, 'state': 'active', 'cleanup_pending': False,
        'vault_ref': vref, 'revision': 3, 'confirmed_account_id': '987654321',
        'confirmed_online_id': 'JogadorPS5',
    }
    prev_hmac = security.hmac_hex('ps5-cloud-device-v1', 'cloud-duid-restaurado')

    @contextmanager
    def fake_tx(*_a, **_k):
        yield object()

    monkeypatch.setattr(ps5_cloud_discovery, 'tx', fake_tx)
    monkeypatch.setattr(ps5_cloud_discovery, '_context', lambda *_a, **_k: (console, account, link))
    monkeypatch.setattr(ps5_cloud_discovery, '_agent_target', lambda *_a, **_k: ('https://agent.invalid', 'tok'))
    monkeypatch.setattr(ps5_cloud_discovery, '_previous_hardware_hmac', lambda *_a, **_k: prev_hmac)

    def fake_agent(target, suffix, method='POST', payload=None):
        if suffix == '/':
            return {'capabilities': ['ps5_cloud_v1']}
        assert suffix == f'/v1/psn/accounts/{aid}/app-link/clients'
        assert payload == {'vault_ref': str(vref)}
        return {'result': 'success', 'clients': [
            {'platform': 'PS5', 'duid': 'cloud-duid-restaurado', 'name': 'PS5 Sala', 'cloud_ready': True},
            {'platform': 'PS5', 'duid': 'cloud-duid-dup-1', 'name': 'PS5', 'cloud_ready': True},
            {'platform': 'PS5', 'duid': 'cloud-duid-dup-2', 'name': 'ps5', 'cloud_ready': True},
        ]}

    monkeypatch.setattr(ps5_cloud_discovery, '_agent_request', fake_agent)
    result = ps5_cloud_discovery.discover_cloud_options(cid, aid)
    assert result['online_id'] == 'JogadorPS5'
    opts = result['options']
    assert len(opts) == 3
    assert opts[0]['name'] == 'PS5 Sala'
    assert opts[0]['previously_linked_on_hardware'] is True
    assert opts[0]['option_id'] is not None
    # Nenhum DUID bruto pode vazar no payload entregue ao navegador.
    assert 'cloud-duid-restaurado' not in str(result)
    assert opts[1]['duplicate_name'] is True and opts[1]['option_id'] is None
    assert opts[2]['duplicate_name'] is True and opts[2]['option_id'] is None

    # Resolução server-side valida contexto e decifra.
    resolved = ps5_cloud_discovery.resolve_cloud_option(opts[0]['option_id'], cid, aid, conn=object())
    assert resolved == {
        'cloud_duid': 'cloud-duid-restaurado',
        'display_name': 'PS5 Sala',
        'previously_linked': True,
    }
    # Mudança de revisão PS App invalida a opção imediatamente.
    link['revision'] = 4
    with pytest.raises(AppError) as err:
        ps5_cloud_discovery.resolve_cloud_option(opts[0]['option_id'], cid, aid, conn=object())
    assert err.value.code == 'ps5_cloud_option_invalid'


def test_discover_cloud_options_requires_agent_capability(monkeypatch):
    cid, pid, aid, agid, vref = (uuid4() for _ in range(5))
    console = {'id': cid, 'owner_user_id': None, 'physical_device_id': pid, 'platform_code': 'PS5',
               'agent_id': agid, 'requested_account': None, 'configured_account': aid}
    account = {'id': aid, 'owner_user_id': None, 'agent_id': agid, 'status': 'linked',
               'account_id': '123', 'agent_action': None}
    link = {'psn_account_id': aid, 'state': 'active', 'cleanup_pending': False,
            'vault_ref': vref, 'revision': 1, 'confirmed_account_id': '123', 'confirmed_online_id': 'TestUser'}

    @contextmanager
    def fake_tx(*_a, **_k):
        yield object()

    monkeypatch.setattr(ps5_cloud_discovery, 'tx', fake_tx)
    monkeypatch.setattr(ps5_cloud_discovery, '_context', lambda *_a, **_k: (console, account, link))
    monkeypatch.setattr(ps5_cloud_discovery, '_agent_target', lambda *_a, **_k: ('https://agent.invalid', 'tok'))
    monkeypatch.setattr(ps5_cloud_discovery, '_agent_request', lambda *_a, **_k: {'capabilities': ['ps5_psn_v1']})

    with pytest.raises(AppError) as err:
        ps5_cloud_discovery.discover_cloud_options(cid, aid)
    assert err.value.code == 'ps5_cloud_agent_outdated'


def test_save_cloud_binding_requires_explicit_confirmation():
    with pytest.raises(AppError) as err:
        ps5_cloud.save_cloud_binding(uuid4(), uuid4(), 'opt', False, SimpleNamespace(user_id=uuid4()))
    assert err.value.code == 'confirmation_required'


def test_require_publish_cloud_binding_d4_policy(monkeypatch):
    # Quando psapp_link_enabled=False -> não bloqueia publicação (apenas aviso forte na tela/log).
    monkeypatch.setattr(ps5_cloud, 'get_settings', lambda _conn: {'psapp_link_enabled': False})
    ps5_cloud.require_publish_cloud_binding(object(), uuid4())

    # Quando psapp_link_enabled=True -> bloqueia PS5 sem vínculo Cloud aprovado.
    monkeypatch.setattr(ps5_cloud, 'get_settings', lambda _conn: {'psapp_link_enabled': True})
    monkeypatch.setattr(ps5_cloud, '_table_exists', lambda _conn: True)
    monkeypatch.setattr(ps5_cloud, 'one', lambda *_a, **_k: {
        'platform_code': 'PS5', 'method': 'remote_play_native',
        'ps5_cloud_binding_id': None, 'valid_binding': None,
    })
    with pytest.raises(AppError) as err:
        ps5_cloud.require_publish_cloud_binding(object(), uuid4(), owner=False)
    assert err.value.code == 'ps5_cloud_binding_required'

    with pytest.raises(AppError) as err_owner:
        ps5_cloud.require_publish_cloud_binding(object(), uuid4(), owner=True)
    assert 'aprovação da equipe' in err_owner.value.message

    # PS5 com vínculo Cloud aprovado -> liberado.
    monkeypatch.setattr(ps5_cloud, 'one', lambda *_a, **_k: {
        'platform_code': 'PS5', 'method': 'remote_play_native',
        'ps5_cloud_binding_id': uuid4(), 'valid_binding': uuid4(),
    })
    ps5_cloud.require_publish_cloud_binding(object(), uuid4())


def test_cloud_suspension_status_handles_missing_binding_without_502(monkeypatch):
    cid = uuid4()

    @contextmanager
    def fake_tx(*_a, **_k):
        yield object()

    monkeypatch.setattr(cloud_suspension, 'tx', fake_tx)
    monkeypatch.setattr(cloud_suspension, 'one', lambda *_a, **_k: {'id': cid})
    monkeypatch.setattr(cloud_suspension, 'console_ref', lambda *_a, **_k: SimpleNamespace(method='remote_play_native'))
    monkeypatch.setattr(cloud_suspension, '_command', Mock(side_effect=AppError(502, 'cloud_binding_missing', 'sem vinculo')))
    assert cloud_suspension.status(cid) == {
        'active': False, 'blocked_until': None, 'cloud_binding_missing': True,
    }


def test_binding_for_dispatch_returns_envelope_or_logs_missing(monkeypatch, caplog):
    cid, pid, aid, bid, vref = (uuid4() for _ in range(5))
    ref = SimpleNamespace(console_id=str(cid), platform_code='PS5')

    @contextmanager
    def fake_tx(*_a, **_k):
        yield object()

    monkeypatch.setattr(ps5_cloud, 'tx', fake_tx)
    monkeypatch.setattr(ps5_cloud, '_table_exists', lambda _c: True)
    monkeypatch.setattr(ps5_cloud, 'one', lambda *_a, **_k: {
        'id': bid, 'console_id': cid, 'physical_device_id': pid, 'psn_account_id': aid,
        'psapp_vault_ref': vref, 'cloud_duid_enc': security.encrypt('cloud-duid-dispatch'),
        'revision': 4, 'account_id': '555', 'confirmed_account_id': '555',
    })
    env = ps5_cloud.binding_for_dispatch(ref, {'capabilities': ['ps5_cloud_v1']})
    assert env == {
        'contract': 'ps5_cloud_v1',
        'console_id': str(cid),
        'physical_device_id': str(pid),
        'psn_account_id': str(aid),
        'vault_ref': str(vref),
        'cloud_duid': 'cloud-duid-dispatch',
        'binding_id': str(bid),
        'revision': 4,
    }
    # Sem capability -> retorna None (fallback legado no agente).
    assert ps5_cloud.binding_for_dispatch(ref, {'capabilities': ['ps5_psn_v1']}) is None

    # Sem vínculo no banco -> retorna None e loga aviso claro.
    monkeypatch.setattr(ps5_cloud, 'one', lambda *_a, **_k: None)
    with caplog.at_level('WARNING'):
        assert ps5_cloud.binding_for_dispatch(ref, {'capabilities': ['ps5_cloud_v1']}) is None
    assert 'preparo_ps5_sem_vinculo_cloud' in caplog.text


def test_list_and_remove_orphans_classification_and_confirmation(monkeypatch):
    agid, c_bound, c_legacy, c_deleted = (uuid4() for _ in range(4))

    @contextmanager
    def fake_tx(*_a, **_k):
        yield object()

    monkeypatch.setattr(ps5_cloud, 'tx', fake_tx)
    monkeypatch.setattr(ps5_cloud, '_table_exists', lambda _c: True)
    monkeypatch.setattr(ps5_cloud, 'one', lambda *_a, **_k: {
        'id': agid, 'name': 'Agente 1', 'endpoint_url': 'https://agent.invalid',
        'outbound_token_enc': security.encrypt('tok'), 'is_simulated': False,
    })

    calls = {'n': 0}
    def fake_all(*_a, **_k):
        calls['n'] += 1
        if calls['n'] == 1:
            return [
                {'id': c_bound, 'code': 'PS5-01', 'name': 'PS5 Um', 'deleted_at': None,
                 'console_identifier': None, 'ps5_cloud_binding_id': uuid4(), 'agent_id': agid},
                {'id': c_legacy, 'code': 'PS5-02', 'name': 'PS5 Dois', 'deleted_at': None,
                 'console_identifier': 'PS5-02', 'ps5_cloud_binding_id': None, 'agent_id': agid},
                {'id': c_deleted, 'code': 'PS5-OLD', 'name': 'PS5 Velho', 'deleted_at': '2026-12-01',
                 'console_identifier': None, 'ps5_cloud_binding_id': None, 'agent_id': agid},
            ]
        return []

    monkeypatch.setattr(ps5_cloud, 'all_', fake_all)
    monkeypatch.setattr(ps5_cloud_discovery, '_agent_request', lambda _t, suffix, *_a, **_k: (
        {'capabilities': ['ps5_cloud_v1']} if suffix == '/' else {
            'entries': [
                {'key': str(c_bound), 'has_other_fields': False, 'suspension_active': False},
                {'key': 'PS5-02', 'has_other_fields': True, 'suspension_active': False},
                {'key': str(c_deleted), 'has_other_fields': False, 'suspension_active': False},
                {'key': 'GHOST-KEY', 'has_other_fields': False, 'suspension_active': False},
            ],
        }
    ))

    report = ps5_cloud.list_orphans(agid)
    assert report['agent_online'] is True and report['agent_supports_cloud_v1'] is True
    by_key = {item['key']: item for item in report['orphans']}
    assert by_key[str(c_bound)]['reason_code'] == 'superseded_by_db'
    assert by_key[str(c_deleted)]['reason_code'] == 'console_deleted'
    assert by_key['GHOST-KEY']['reason_code'] == 'unknown_console'
    assert [item['key'] for item in report['legacy_in_use']] == ['PS5-02']

    # Remoção sem confirmação exata ou motivo curto é recusada.
    principal = SimpleNamespace(user_id=uuid4())
    with pytest.raises(AppError) as err1:
        ps5_cloud.remove_orphan(agid, 'agent_config', 'GHOST-KEY', 'WRONG', 'Motivo valido longo', principal)
    assert err1.value.code == 'confirmation_required'
    with pytest.raises(AppError) as err2:
        ps5_cloud.remove_orphan(agid, 'agent_config', 'GHOST-KEY', 'GHOST-KEY', 'curto', principal)
    assert err2.value.code == 'reason_required'


def test_psapp_inventory_d6_prefers_cloud_duid_over_remote_play_duid(monkeypatch):
    """D6: inventário envia o DUID Cloud de ps5_cloud_bindings quando presente."""
    cid, aid, sid, vref = (uuid4() for _ in range(4))
    captured = {}

    monkeypatch.setattr(psapp_inventory.flow, 'require_enabled', lambda _c: None)
    monkeypatch.setattr(psapp_inventory.flow, '_transport', lambda *_a: ('https://agent.invalid', 'tok'))
    monkeypatch.setattr(psapp_inventory.flow, '_send', lambda _t, action, payload: (
        captured.update(action=action, payload=payload) or {'result': 'success', 'codes': ['PPSA12345']}
    ))
    ctx = {
        'selection_id': sid, 'selection_revision': 1, 'link_revision': 1,
        'vault_ref': vref, 'agent_id': uuid4(),
        'device_identity_enc': security.encrypt('ab' * 32),          # DUID Remote Play
        'cloud_duid_enc': security.encrypt('cloud-duid-distinct-1'),  # DUID Cloud PS App
        'psn_account_id': aid, 'console_id': cid,
    }
    monkeypatch.setattr(psapp_inventory, '_context', lambda *_a, **_k: ctx)
    monkeypatch.setattr(psapp_inventory, '_latest', lambda *_a, **_k: None)
    monkeypatch.setattr(psapp_inventory, '_view', lambda *_a, **_k: {'result': 'success'})
    monkeypatch.setattr(psapp_inventory, 'audit_event', lambda *_a, **_k: None)

    from datetime import datetime, timezone
    now = datetime(2026, 12, 15, tzinfo=timezone.utc)
    def fake_one(_conn, sql, _params=()):
        if 'pg_try_advisory_xact_lock' in sql:
            return {'acquired': True}
        if 'clock_timestamp()' in sql:
            return {'instant': now}
        return {'id': uuid4(), 'result': 'success', 'codes': ['PPSA12345'], 'captured_at': now}

    monkeypatch.setattr(psapp_inventory, 'one', fake_one)
    psapp_inventory._read(object(), aid, cid, refresh=True)
    assert captured['action'] == 'inventory'
    assert captured['payload']['duid'] == 'cloud-duid-distinct-1'
    assert captured['payload']['duid'] != 'ab' * 32


def test_r1_active_suspension_blocks_owner_remove_and_save_replacement_and_allows_missing(monkeypatch):
    """R1: suspensão Cloud ativa bloqueia remoção (owner) e substituição em save_cloud_binding;
    cloud_binding_missing (active=False) não bloqueia."""
    cid, aid, owner_id, agid = (uuid4() for _ in range(4))
    principal = SimpleNamespace(user_id=owner_id)
    suspension_state = {'active': True, 'blocked_until': '2026-12-15T12:00:00+00:00'}

    class _DummyConn:
        def execute(self, *_a, **_k):
            return SimpleNamespace(rowcount=1)

    @contextmanager
    def fake_tx(*_a, **_k):
        yield _DummyConn()

    from app.services import cloud_suspension
    monkeypatch.setattr(ps5_cloud, 'tx', fake_tx)
    monkeypatch.setattr(ps5_cloud, '_table_exists', lambda _c: True)
    monkeypatch.setattr(cloud_suspension, 'status', lambda _cid: dict(suspension_state))

    # 1) Proprietário tentando remover com suspensão ativa -> bloqueado (409).
    monkeypatch.setattr(ps5_cloud, 'one', lambda _c, sql, _p=(): (
        {'owner_user_id': owner_id} if 'select owner_user_id' in sql else None
    ))
    with pytest.raises(AppError) as err_owner:
        ps5_cloud.remove_cloud_binding(cid, 'Tentativa de remover com suspensao', principal, owner_user_id=owner_id)
    assert err_owner.value.status == 409
    assert err_owner.value.code == 'cloud_suspension_active'

    # 2) Outro proprietário recebe 404 sem sequer sondar a suspensão.
    probed = {'called': False}
    monkeypatch.setattr(cloud_suspension, 'status', lambda _cid: probed.update(called=True) or dict(suspension_state))
    with pytest.raises(AppError) as err_other:
        ps5_cloud.remove_cloud_binding(cid, 'Outro proprietario tentando', principal, owner_user_id=uuid4())
    assert err_other.value.status == 404
    assert probed['called'] is False

    # 3) Substituição via save_cloud_binding com vínculo existente + suspensão ativa -> bloqueado (409).
    monkeypatch.setattr(cloud_suspension, 'status', lambda _cid: dict(suspension_state))
    monkeypatch.setattr(ps5_cloud_discovery, 'resolve_cloud_option',
                        lambda *_a, **_k: {'cloud_duid': 'new-duid', 'previously_linked': False, 'display_name': 'PS5'})
    monkeypatch.setattr(ps5_cloud, 'one', lambda _c, sql, _p=(): (
        {'1': 1} if 'from ps5_cloud_bindings' in sql else None
    ))
    discover_called = {'n': 0}
    monkeypatch.setattr(ps5_cloud_discovery, 'discover_cloud_options',
                        lambda *_a, **_k: discover_called.update(n=discover_called['n'] + 1) or {'options': []})
    with pytest.raises(AppError) as err_replace:
        ps5_cloud.save_cloud_binding(cid, aid, 'opt-1', True, principal, owner_user_id=owner_id, agent_id=agid)
    assert err_replace.value.status == 409
    assert err_replace.value.code == 'cloud_suspension_active'
    assert discover_called['n'] == 0

    # 4) Fail-open controlado: cloud_binding_missing (active=False) permite prosseguir.
    suspension_state.clear()
    suspension_state.update({'active': False, 'blocked_until': None, 'cloud_binding_missing': True})
    ps5_cloud._check_no_active_suspension(None, cid)


def test_r2_remove_orphan_db_binding_rejects_active_binding_and_wrong_agent(monkeypatch):
    """R2: remove_orphan(source='db_binding') recalcula condição de órfão e exige agent_id."""
    agid, other_agid, bid = uuid4(), uuid4(), uuid4()
    principal = SimpleNamespace(user_id=uuid4())

    @contextmanager
    def fake_tx(*_a, **_k):
        yield object()

    monkeypatch.setattr(ps5_cloud, 'tx', fake_tx)
    monkeypatch.setattr(ps5_cloud, '_table_exists', lambda _c: True)

    # Caso 1: vínculo ativo do mesmo agente (não passa no filtro de órfão) -> 409 not_an_orphan.
    def fake_one_active(_conn, sql, _params=()):
        if 'c.deleted_at is not null' in sql:
            return None
        return {'id': bid, 'agent_id': agid}

    monkeypatch.setattr(ps5_cloud, 'one', fake_one_active)
    with pytest.raises(AppError) as err_active:
        ps5_cloud.remove_orphan(agid, 'db_binding', str(bid), str(bid), 'Motivo valido longo', principal)
    assert err_active.value.status == 409
    assert err_active.value.code == 'not_an_orphan'

    # Caso 2: vínculo pertence a outro agente -> 404.
    def fake_one_other_agent(_conn, sql, _params=()):
        if 'c.deleted_at is not null' in sql:
            return None
        return {'id': bid, 'agent_id': other_agid}

    monkeypatch.setattr(ps5_cloud, 'one', fake_one_other_agent)
    with pytest.raises(AppError) as err_wrong:
        ps5_cloud.remove_orphan(agid, 'db_binding', str(bid), str(bid), 'Motivo valido longo', principal)
    assert err_wrong.value.status == 404

    # Caso 3: chave não-UUID -> 404 limpo.
    with pytest.raises(AppError) as err_bad:
        ps5_cloud.remove_orphan(agid, 'db_binding', 'not-a-uuid', 'not-a-uuid', 'Motivo valido longo', principal)
    assert err_bad.value.status == 404


def test_card346_standalone_save_blocks_unsaved_agent_and_unified_flow_allows_it(monkeypatch):
    """Card #346: endpoint standalone falha com 409 claro se agente ainda não foi salvo; fluxo unificado permite."""
    cid, pid, aid, agid, vref = (uuid4() for _ in range(5))
    console = {
        'id': cid, 'owner_user_id': None, 'physical_device_id': pid, 'platform_code': 'PS5',
        'saved_agent_id': None, 'agent_id': agid, 'requested_account': None, 'configured_account': None,
        'owner_approved_at': None, 'owner_review_status': None,
    }
    account = {'id': aid, 'owner_user_id': None, 'agent_id': agid, 'status': 'linked', 'account_id': '123', 'agent_action': None}
    link = {'psn_account_id': aid, 'state': 'active', 'cleanup_pending': False, 'vault_ref': vref, 'revision': 1}
    prepared = {
        'resolved': {'cloud_duid': 'cloud-duid-new-1', 'display_name': 'PS5 Sala', 'previously_linked': False},
        'fresh': {'options': [{'option_id': 'fresh-opt', 'name': 'PS5 Sala'}]},
        'option_id': 'orig-opt',
        'account_id': aid,
        'agent_id': agid,
    }
    monkeypatch.setattr(ps5_cloud_discovery, '_context', lambda *_a, **_k: (console, account, link))
    monkeypatch.setattr(
        ps5_cloud_discovery,
        'resolve_cloud_option',
        lambda *_a, **_k: {'cloud_duid': 'cloud-duid-new-1', 'display_name': 'PS5 Sala', 'previously_linked': False},
    )

    with pytest.raises(AppError) as err:
        ps5_cloud.verify_prepared_cloud_binding(
            object(), cid, aid, prepared, agent_id=agid, require_saved_connection=True,
        )
    assert err.value.status == 409
    assert err.value.code == 'ps5_connection_save_required'

    verified = ps5_cloud.verify_prepared_cloud_binding(
        object(), cid, aid, prepared, agent_id=agid, require_saved_connection=False,
    )
    assert verified['cloud_duid'] == 'cloud-duid-new-1'
    assert verified['display_name'] == 'PS5 Sala'


def test_card346_prepare_ps5_cloud_validates_confirmation_and_scope(monkeypatch):
    """Card #346: _prepare_ps5_cloud exige confirmação booleana, plataforma PS5, método real e escopo admin."""
    from app.services import connection_config

    cid, aid, agid = uuid4(), uuid4(), uuid4()

    @contextmanager
    def fake_tx(*_a, **_k):
        yield object()

    monkeypatch.setattr(connection_config, 'tx', fake_tx)
    monkeypatch.setattr(connection_config, 'one', lambda *_a, **_k: {'platform_code': 'PS5'})

    # Sem option_id -> None.
    body_empty = connection_config.ConnectionIn(method='remote_play_native', network_route='internet_psn', agent_id=agid, psn_account_id=aid)
    assert connection_config._prepare_ps5_cloud(cid, body_empty, None) is None

    # Owner não usa _prepare_ps5_cloud em apply_connection (usa proposta em owner.py).
    body_opt = connection_config.ConnectionIn(
        method='remote_play_native', network_route='internet_psn', agent_id=agid, psn_account_id=aid,
        ps5_cloud_option_id='opt-1', ps5_cloud_confirmed=True,
    )
    with pytest.raises(AppError) as err_owner:
        connection_config._prepare_ps5_cloud(cid, body_opt, uuid4())
    assert err_owner.value.code == 'ps5_cloud_invalid'

    # Sem ps5_cloud_confirmed=True -> confirmation_required.
    body_unconfirmed = connection_config.ConnectionIn(
        method='remote_play_native', network_route='internet_psn', agent_id=agid, psn_account_id=aid,
        ps5_cloud_option_id='opt-1', ps5_cloud_confirmed=False,
    )
    with pytest.raises(AppError) as err_conf:
        connection_config._prepare_ps5_cloud(cid, body_unconfirmed, None)
    assert err_conf.value.code == 'confirmation_required'

    # Método simulated -> ps5_cloud_invalid.
    body_sim = connection_config.ConnectionIn(
        method='simulated', agent_id=agid, psn_account_id=aid,
        ps5_cloud_option_id='opt-1', ps5_cloud_confirmed=True,
    )
    with pytest.raises(AppError) as err_sim:
        connection_config._prepare_ps5_cloud(cid, body_sim, None)
    assert err_sim.value.code == 'ps5_cloud_invalid'


def test_card346_r1_unified_invalidation_blocks_active_suspension(monkeypatch):
    """Card #346 (R1): alteração unificada sem ps5_cloud_option_id que invalidaria vínculo Cloud ativo
    (desativar, trocar conta PSN ou trocar agente) é bloqueada com 409 se houver suspensão ativa."""
    from app.services import connection_config

    cid, aid, other_aid, agid, other_agid = (uuid4() for _ in range(5))

    @contextmanager
    def fake_tx(*_a, **_k):
        yield object()

    def fake_one(_conn, sql, _params=()):
        if 'from ps5_cloud_bindings' in sql:
            return {'psn_account_id': aid}
        if 'from console_connection_configs' in sql:
            return {'agent_id': agid, 'ps5_cloud_binding_id': uuid4()}
        return {'platform_code': 'PS5'}

    suspension_calls = {'n': 0}
    def active_suspension(_cid):
        suspension_calls['n'] += 1
        return {'active': True, 'blocked_until': '2026-12-15T12:00:00+00:00'}

    monkeypatch.setattr(connection_config, 'tx', fake_tx)
    monkeypatch.setattr(connection_config, 'one', fake_one)
    monkeypatch.setattr(ps5_cloud, '_table_exists', lambda _c: True)
    monkeypatch.setattr(cloud_suspension, 'status', active_suspension)

    # 1) Alteração neutra (mesmo método, mesma conta, mesmo agente) não invalida Cloud nem consulta suspensão.
    neutral = connection_config.ConnectionIn(
        method='remote_play_native', network_route='internet_psn', agent_id=agid, psn_account_id=aid,
        keep_awake_minutes=30,
    )
    assert connection_config._prepare_ps5_cloud(cid, neutral, None) is None
    assert suspension_calls['n'] == 0

    # 2) Desativar conexão (method='unconfigured') -> invalidaria vínculo Cloud -> 409 cloud_suspension_active.
    with pytest.raises(AppError) as err_unconf:
        connection_config._prepare_ps5_cloud(cid, connection_config.ConnectionIn(method='unconfigured'), None)
    assert err_unconf.value.status == 409 and err_unconf.value.code == 'cloud_suspension_active'

    # 3) Trocar conta PSN -> invalidaria vínculo Cloud -> 409 cloud_suspension_active.
    with pytest.raises(AppError) as err_acc:
        connection_config._prepare_ps5_cloud(
            cid,
            connection_config.ConnectionIn(
                method='remote_play_native', network_route='internet_psn', agent_id=agid, psn_account_id=other_aid,
            ),
            None,
        )
    assert err_acc.value.status == 409 and err_acc.value.code == 'cloud_suspension_active'

    # 4) Trocar agente -> invalidaria vínculo Cloud -> 409 cloud_suspension_active.
    with pytest.raises(AppError) as err_ag:
        connection_config._prepare_ps5_cloud(
            cid,
            connection_config.ConnectionIn(
                method='remote_play_native', network_route='internet_psn', agent_id=other_agid, psn_account_id=aid,
            ),
            None,
        )
    assert err_ag.value.status == 409 and err_ag.value.code == 'cloud_suspension_active'


def test_card356_remote_play_and_cloud_safe_name_strip_consistently():
    from app.services import ps5_discovery

    account = {'id': 'acc-1', 'account_id': '1234567890'}
    assert ps5_discovery._safe_name('  PS5-TDF-0001  ', account, []) == 'PS5-TDF-0001'
    assert ps5_cloud_discovery._safe_name('  PS5-TDF-0001  ', account, []) == 'PS5-TDF-0001'
    assert ps5_discovery._safe_name('   ', account, []) == 'PS5'


def test_card356_cloud_binding_summary_reports_psapp_ready_false_before_account_saved(monkeypatch):
    """Console novo sem psn_account_id salvo retorna psapp_ready=False; frontend não pode bloquear consulta por isso."""
    cid = uuid4()
    monkeypatch.setattr(ps5_cloud, '_table_exists', lambda _c: True)
    monkeypatch.setattr(ps5_cloud, 'one', lambda *_a, **_k: {
        'platform_code': 'PS5', 'owner_user_id': None, 'owner_ps5_cloud_binding_id': None,
        'owner_requested_psn_account_id': None, 'agent_id': None, 'method': 'unconfigured',
        'psn_account_id': None, 'ps5_cloud_binding_id': None,
    })
    summary = ps5_cloud.cloud_binding_summary(object(), cid)
    assert summary['status'] == 'psapp_required'
    assert summary['psapp_ready'] is False


def test_card356_discover_cloud_options_duplicate_case_and_outer_spaces_vs_internal_space(monkeypatch):
    """Backend marca duplicados por strip+casefold (sem colapsar espaços internos)."""
    cid, pid, aid, agid, vref = (uuid4() for _ in range(5))
    console = {
        'id': cid, 'owner_user_id': None, 'physical_device_id': pid, 'platform_code': 'PS5',
        'agent_id': agid, 'requested_account': None, 'configured_account': aid,
        'owner_approved_at': None, 'owner_review_status': None,
    }
    account = {
        'id': aid, 'owner_user_id': None, 'agent_id': agid, 'status': 'linked',
        'account_id': '987654321', 'agent_action': None,
    }
    link = {
        'psn_account_id': aid, 'state': 'active', 'cleanup_pending': False,
        'vault_ref': vref, 'revision': 1, 'confirmed_account_id': '987654321',
        'confirmed_online_id': 'JogadorPS5',
    }

    @contextmanager
    def fake_tx(*_a, **_k):
        yield object()

    monkeypatch.setattr(ps5_cloud_discovery, 'tx', fake_tx)
    monkeypatch.setattr(ps5_cloud_discovery, '_context', lambda *_a, **_k: (console, account, link))
    monkeypatch.setattr(ps5_cloud_discovery, '_agent_target', lambda *_a, **_k: ('https://agent.invalid', 'tok'))
    monkeypatch.setattr(ps5_cloud_discovery, '_previous_hardware_hmac', lambda *_a, **_k: None)

    def fake_agent(_target, suffix, method='POST', payload=None):
        if suffix == '/':
            return {'capabilities': ['ps5_cloud_v1']}
        return {'result': 'success', 'clients': [
            {'platform': 'PS5', 'duid': 'duid-dup-1', 'name': '  PS5 Sala ', 'cloud_ready': True},
            {'platform': 'PS5', 'duid': 'duid-dup-2', 'name': 'ps5 sala', 'cloud_ready': True},
            {'platform': 'PS5', 'duid': 'duid-distinct', 'name': 'PS5  Sala', 'cloud_ready': True},
        ]}

    monkeypatch.setattr(ps5_cloud_discovery, '_agent_request', fake_agent)
    opts = ps5_cloud_discovery.discover_cloud_options(cid, aid)['options']
    assert len(opts) == 3
    # Mesma grafia após strip+casefold -> ambos bloqueados como duplicados.
    assert opts[0]['duplicate_name'] is True and opts[0]['option_id'] is None
    assert opts[1]['duplicate_name'] is True and opts[1]['option_id'] is None
    # Espaço interno duplo permanece nome distinto (regra restritiva do backend).
    assert opts[2]['duplicate_name'] is False and opts[2]['option_id'] is not None


def test_card356_apply_approved_cloud_binding_sql_guards_console_account_and_validation(monkeypatch):
    """apply_approved_cloud_binding só promove binding aprovado do mesmo console/conta e nunca toca validated_at."""
    cid, bid = uuid4(), uuid4()
    executed = []
    select_sql = {}

    class FakeConn:
        def execute(self, sql, params=()):
            executed.append((sql, params))

    monkeypatch.setattr(ps5_cloud, '_table_exists', lambda _c: True)

    def fake_one(_conn, sql, params):
        select_sql['sql'] = sql
        select_sql['params'] = params
        return {'binding_id': bid}

    monkeypatch.setattr(ps5_cloud, 'one', fake_one)
    ps5_cloud.apply_approved_cloud_binding(FakeConn(), cid)

    sql_lower = select_sql['sql'].lower()
    assert 'b.invalidated_at is null' in sql_lower
    assert 'b.approved_at is not null' in sql_lower
    assert 'b.console_id=c.id' in sql_lower
    assert 'b.psn_account_id=cfg.psn_account_id' in sql_lower
    assert len(executed) == 1
    assert 'ps5_cloud_binding_id=%s' in executed[0][0].lower()
    assert 'validated_at' not in executed[0][0].lower()
    assert executed[0][1] == (bid, cid)

    # Sem vínculo compatível (ex.: outra conta, outro console ou não aprovado) -> não executa UPDATE.
    executed.clear()
    monkeypatch.setattr(ps5_cloud, 'one', lambda *_a, **_k: None)
    ps5_cloud.apply_approved_cloud_binding(FakeConn(), cid)
    assert executed == []
