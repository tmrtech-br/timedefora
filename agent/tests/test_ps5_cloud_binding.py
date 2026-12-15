"""Card #337: endpoints ps5_cloud_v1, listagem PS App, validação por vault_ref e órfãos legados."""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from consoleagent import cloud_binding, cloud_launch
from consoleagent.config import AgentConfig, load
from consoleagent.inventory import list_cloud_clients
from consoleagent.psn_routes import create_psn_router
from consoleagent.runtime import ConsoleRuntime, Deps, Job, Target, target_from
from consoleagent.server import create_app
from remoteplay.psn.accounts import PsnAccountStore

AUTH = {'Authorization': 'Bearer synthetic'}


class _FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def cloud(self, method, resource, *, params=None, data=None, before_send=None):
        self.calls.append((method, resource, params))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class _PlainProtector:
    def encrypt(self, data: bytes) -> bytes:
        return data

    def decrypt(self, data: bytes) -> bytes:
        return data


def test_list_cloud_clients_paginates_filters_and_never_logs_duid(caplog):
    page1 = [{'platform': 'PS5', 'duid': f'cloud-duid-{i}', 'device': {'name': f'PS5-{i}', 'enabledFeatures': []}} for i in range(10)]
    page2 = [
        {'platform': 'PS4', 'duid': 'ignored-ps4', 'device': {'name': 'PS4'}},
        {'platform': 'PS5', 'duid': 'cloud-duid-last', 'device': {'name': 'Sala\x07'}},
    ]
    client = _FakeClient([(200, {'clients': page1}), (200, {'clients': page2})])
    with caplog.at_level(logging.DEBUG):
        result = list_cloud_clients(client)
    assert result['result'] == 'success'
    assert len(result['clients']) == 11
    assert result['clients'][-1] == {'platform': 'PS5', 'duid': 'cloud-duid-last', 'name': 'Sala', 'cloud_ready': True}
    assert client.calls == [
        ('GET', 'clients', {'platform': 'PS5', 'includeFields': 'device', 'limit': 10, 'offset': 0}),
        ('GET', 'clients', {'platform': 'PS5', 'includeFields': 'device', 'limit': 10, 'offset': 10}),
    ]
    assert 'cloud-duid' not in caplog.text


@pytest.mark.parametrize('response,expected_result', [
    ((500, {}), 'unavailable'),
    ((200, {'clients': [{'platform': 'PS5', 'duid': '../bad', 'device': {'name': 'X'}}]}), 'invalid'),
    ((200, {'clients': [
        {'platform': 'PS5', 'duid': 'dup-1', 'device': {'name': 'A'}},
        {'platform': 'PS5', 'duid': 'dup-1', 'device': {'name': 'B'}},
    ]}), 'invalid'),
    ((200, {'clients': 'not-a-list'}), 'invalid'),
])
def test_list_cloud_clients_rejects_invalid_or_duplicate_payloads(response, expected_result, caplog):
    with caplog.at_level(logging.WARNING):
        result = list_cloud_clients(_FakeClient([response]))
    assert result['result'] == expected_result
    assert result['clients'] == []
    assert 'dup-1' not in caplog.text


def test_psapp_clients_route_validates_auth_and_vault_ref(tmp_path, monkeypatch):
    vault_path = tmp_path / 'psn.json'
    app_path = tmp_path / 'psn.json.app'
    protector = _PlainProtector()
    record_id = str(uuid4())
    vault_ref = str(uuid4())
    PsnAccountStore(app_path, protector=protector).upsert(
        record_id, 'PS App', account_id='AQAAAAAAAAA=', online_id='JogadorPS5',
        status='linked', vault_ref=vault_ref, access_token='tok', refresh_token='ref', expires_at=9999999999,
    )
    from consoleagent import inventory
    monkeypatch.setattr(inventory, 'list_cloud_clients', lambda app: {
        'result': 'success',
        'clients': [{'platform': 'PS5', 'duid': 'cloud-duid-abc', 'name': 'PS5 Sala', 'cloud_ready': True}],
    })
    api_app = FastAPI()
    api_app.include_router(create_psn_router('synthetic', data_path=vault_path, protector=protector))
    with TestClient(api_app) as client:
        path = f'/v1/psn/accounts/{record_id}/app-link/clients'
        assert client.post(path, json={'vault_ref': vault_ref}).status_code == 401
        bad = client.post(path, headers=AUTH, json={'vault_ref': str(uuid4())})
        assert bad.status_code == 200 and bad.json()['reason'] == 'link_changed'
        extra = client.post(path, headers=AUTH, json={'vault_ref': vault_ref, 'duid': 'secret'})
        assert extra.status_code == 422 and 'secret' not in extra.text
        ok = client.post(path, headers=AUTH, json={'vault_ref': vault_ref})
        assert ok.status_code == 200
        assert ok.json()['clients'][0]['duid'] == 'cloud-duid-abc'


def test_target_from_validates_cloud_binding_against_local_vault_and_keeps_legacy_fallback(tmp_path, monkeypatch, caplog):
    cid, pid, aid, bid, vref = (str(uuid4()) for _ in range(5))
    store = PsnAccountStore(tmp_path / 'app.json', protector=_PlainProtector())
    store.upsert(aid, 'PS App', account_id='AQAAAAAAAAA=', online_id='OwnerPS5',
                 status='linked', vault_ref=vref, access_token='t', refresh_token='r', expires_at=9999999999)
    monkeypatch.setattr(cloud_binding, 'shared_store', lambda *_a, **_k: store)

    cfg = AgentConfig('http://127.0.0.1:8000', 'tok', 'synthetic',
                      consoles={cid: {'ps5_cloud_duid': 'legacy-duid'}})
    # Fallback legado continua funcionando sem ps5_cloud_binding (e ignora ps5_cloud_duid solto).
    legacy_target = target_from(cfg, cid, {'target': {'platform_code': 'PS5', 'ps5_cloud_duid': 'untrusted'}})
    assert legacy_target.ps5_cloud_duid == 'legacy-duid'

    # Envelope válido prevalece sobre config.json legado e registra conflito sem vazar DUID.
    valid_body = {'target': {
        'platform_code': 'PS5',
        'physical_device_id': pid,
        'psn_account_id': aid,
        'ps5_cloud_binding': {
            'contract': 'ps5_cloud_v1',
            'console_id': cid,
            'physical_device_id': pid,
            'psn_account_id': aid,
            'binding_id': bid,
            'vault_ref': vref,
            'revision': 2,
            'cloud_duid': 'central-cloud-duid-99',
        },
    }}
    with caplog.at_level(logging.WARNING):
        bound = target_from(cfg, cid, valid_body)
    assert bound.ps5_cloud_duid == 'central-cloud-duid-99'
    assert bound.ps5_cloud_binding_revision == (bid, 2, vref)
    assert 'ps5_cloud_conflito_legado' in caplog.text
    assert 'central-cloud-duid-99' not in caplog.text

    # Divergência de vault_ref, console_id ou contrato é recusada.
    for mutate in (
        lambda b: b.update(vault_ref=str(uuid4())),
        lambda b: b.update(console_id=str(uuid4())),
        lambda b: b.update(contract='wrong'),
        lambda b: b.update(cloud_duid='../bad'),
    ):
        broken = json.loads(json.dumps(valid_body))
        mutate(broken['target']['ps5_cloud_binding'])
        with pytest.raises(ValueError):
            target_from(cfg, cid, broken)


def test_runtime_logs_warning_and_flags_missing_cloud_binding(caplog):
    cfg = AgentConfig('fake', 'fake', 'fake', ps5_cloud_launch_enabled=True)
    link = SimpleNamespace(kind='direct', running=True)
    rt = ConsoleRuntime(cfg, Deps(link=link))
    t = Target('cid-missing', 'internet_psn', None, 'PS5', '', '', psn_account_id='acc-1', ps5_cloud_duid='')
    j = Job('prepare', 'game', reservation_id='res-1')
    rt.job = j
    with caplog.at_level(logging.WARNING):
        rt._cloud_preflight(t, j, {'title_id': 'PPSA12345'})
    assert j.data['cloud_binding_missing'] is True
    assert 'ps5_cloud_sem_vinculo console_id=cid-missing acao=prepare' in caplog.text

    caplog.clear()
    rt.session_id = 'sess-1'
    with caplog.at_level(logging.WARNING):
        rt._exit_reopen('sess-1', t, 'PPSA12345', 1)
    assert 'ps5_cloud_sem_vinculo console_id=cid-missing acao=exit_reopen' in caplog.text


def test_cloud_suspension_accepts_ps5_cloud_binding_and_reports_missing_binding(tmp_path, monkeypatch):
    cid, pid, aid, bid, vref = (str(uuid4()) for _ in range(5))
    monkeypatch.setattr(cloud_launch, 'JOURNAL_DIR', tmp_path)
    journal = cloud_launch._Journal(tmp_path, 'cloud-duid-bound', lambda: 100)
    journal.save(dict(state='inconclusive', blocked_until=4102444800,
                      operation_id='op', reservation_id='r', title_id='PPSA12345'))
    store = PsnAccountStore(tmp_path / 'app.json', protector=_PlainProtector())
    store.upsert(aid, 'PS App', account_id='AQAAAAAAAAA=', online_id='OwnerPS5',
                 status='linked', vault_ref=vref, access_token='t', refresh_token='r', expires_at=9999999999)
    monkeypatch.setattr(cloud_binding, 'shared_store', lambda *_a, **_k: store)

    cfg = AgentConfig('unused', 'synthetic', 'synthetic', consoles={})
    with TestClient(create_app(cfg)) as client:
        missing = client.post(f'/v1/cloud-suspensions/{cid}/status', headers=AUTH, json={'target': {}})
        assert missing.status_code == 422
        assert missing.json()['code'] == 'cloud_binding_missing'

        ok = client.post(f'/v1/cloud-suspensions/{cid}/status', headers=AUTH, json={'target': {
            'physical_device_id': pid,
            'psn_account_id': aid,
            'ps5_cloud_binding': {
                'contract': 'ps5_cloud_v1',
                'console_id': cid,
                'physical_device_id': pid,
                'psn_account_id': aid,
                'binding_id': bid,
                'vault_ref': vref,
                'revision': 1,
                'cloud_duid': 'cloud-duid-bound',
            },
        }})
        assert ok.status_code == 200
        assert ok.json()['data']['active'] is True


def test_legacy_orphan_inspection_and_confirmed_removal_preserves_other_fields(tmp_path, monkeypatch):
    journal_dir = tmp_path / 'journal'
    journal_dir.mkdir()
    monkeypatch.setattr(cloud_launch, 'JOURNAL_DIR', journal_dir)
    cfg_path = tmp_path / 'config.json'
    cfg_path.write_text(json.dumps({
        'api_url': 'http://127.0.0.1:8000',
        'agent_token': 'agent-tok',
        'api_to_agent_token': 'synthetic',
        'consoles': {
            'ORPHAN-ONLY': {'ps5_cloud_duid': 'secret-duid-1'},
            'WITH-OTHER': {'ps5_cloud_duid': 'secret-duid-2', 'regist_key': '2ebf539d', 'passcode': '1234'},
            'QUARANTINED': {'ps5_cloud_duid': 'secret-duid-3'},
        },
    }), encoding='utf-8')
    q_journal = cloud_launch._Journal(tmp_path / 'journal', 'secret-duid-3', lambda: 100)
    q_journal.save(dict(state='inconclusive', blocked_until=4102444800,
                        operation_id='op', reservation_id='r', title_id='PPSA12345'))
    cfg = load(cfg_path)

    with TestClient(create_app(cfg)) as client:
        assert client.get('/v1/cloud-bindings/legacy').status_code == 401
        listed = client.get('/v1/cloud-bindings/legacy', headers=AUTH)
        assert listed.status_code == 200
        assert 'secret-duid' not in listed.text
        assert '2ebf539d' not in listed.text
        by_key = {item['key']: item for item in listed.json()['entries']}
        assert by_key['ORPHAN-ONLY']['has_other_fields'] is False
        assert by_key['WITH-OTHER']['has_other_fields'] is True
        assert by_key['QUARANTINED']['suspension_active'] is True

        # Sem confirmação exata -> 422
        assert client.post('/v1/cloud-bindings/legacy/remove', headers=AUTH,
                           json={'key': 'ORPHAN-ONLY', 'confirm_key': 'WRONG'}).status_code == 422
        # Quarentena ativa -> 409 (não pode driblar suspensão)
        assert client.post('/v1/cloud-bindings/legacy/remove', headers=AUTH,
                           json={'key': 'QUARANTINED', 'confirm_key': 'QUARANTINED'}).status_code == 409

        # Remove entrada com outros campos -> preserva regist_key/passcode
        r1 = client.post('/v1/cloud-bindings/legacy/remove', headers=AUTH,
                         json={'key': 'WITH-OTHER', 'confirm_key': 'WITH-OTHER'})
        assert r1.status_code == 200 and r1.json()['removed_section'] is False
        # Remove entrada que só tinha ps5_cloud_duid -> remove seção inteira
        r2 = client.post('/v1/cloud-bindings/legacy/remove', headers=AUTH,
                         json={'key': 'ORPHAN-ONLY', 'confirm_key': 'ORPHAN-ONLY'})
        assert r2.status_code == 200 and r2.json()['removed_section'] is True

    saved = json.loads(cfg_path.read_text(encoding='utf-8'))
    assert 'ORPHAN-ONLY' not in saved['consoles']
    assert saved['consoles']['WITH-OTHER'] == {'regist_key': '2ebf539d', 'passcode': '1234'}
    assert saved['consoles']['QUARANTINED'] == {'ps5_cloud_duid': 'secret-duid-3'}
