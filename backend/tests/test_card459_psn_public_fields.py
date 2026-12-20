"""Card 459: testes de integracao com banco descartavel garantindo que credenciais PSN nunca saem em respostas ou logs."""
import json
import logging
import uuid

import pytest

from app.core import security
from app.core.db import insert, one, tx
from app.routers import psn_accounts
from app.services import psn_oauth
from conftest import admin_api, enrollment_payload, login, make_user

FORBIDDEN_KEYS = {
    'credentials_enc',
    'access_token',
    'refresh_token',
    'outbound_token_enc',
    'npsso',
    'code_verifier',
    'created_by',
    'login_started_at',
    'sony_tested_at',
}


@pytest.fixture(autouse=True)
def local_agent_exception(monkeypatch):
    monkeypatch.setenv('AGENT_ENDPOINT_ALLOWLIST', '{"http://127.0.0.1:18765":["127.0.0.1/32"]}')


def _make_owner(username='dono_card459'):
    user = make_user(username=username, email=f'{username}@teste.com', roles=('owner',))
    api = login(user)
    policy = api.get('/owner/terms').json()
    assert api.post('/owner/enrollment', json=enrollment_payload(policy)).status_code == 200
    return api, user


def _assert_no_secrets_in_response(response, secrets: tuple[str, ...]):
    text = response.text
    for secret in secrets:
        assert secret not in text


def _assert_public_account_payload(payload: dict):
    assert isinstance(payload, dict)
    assert set(payload).issubset(psn_accounts._PUBLIC_ACCOUNT_FIELDS)
    assert not FORBIDDEN_KEYS.intersection(payload)


def test_admin_psn_endpoints_never_expose_credentials_enc_or_non_public_fields(monkeypatch, caplog):
    admin, _ = admin_api('admin_c459')
    operator, _ = admin_api('op_c459', role='operator')

    agent = admin.post('/admin/agents', json={
        'name': f'pc-{uuid.uuid4().hex[:8]}',
        'host_name': 'pc',
        'endpoint_url': 'http://127.0.0.1:18765',
    })
    assert agent.status_code == 201, agent.text
    agent_id = agent.json()['id']

    # 1. POST /admin/psn-accounts
    created = admin.post('/admin/psn-accounts', json={'label': 'Conta Admin 459', 'agent_id': agent_id})
    assert created.status_code == 201, created.text
    account = created.json()
    aid = account['id']
    _assert_public_account_payload(account)
    assert account['label'] == 'Conta Admin 459'
    assert account['agent_id'] == agent_id

    # Grava credencial cifrada sintetica diretamente no banco descartavel para testar vazamento real.
    raw_access = 'at-sintetico-459-nunca-expor'
    raw_refresh = 'rt-sintetico-459-nunca-expor'
    cipher_blob = security.encrypt(json.dumps({
        'access_token': raw_access,
        'refresh_token': raw_refresh,
        'expires_at': 1893456000,
    }))
    secrets = (cipher_blob, raw_access, raw_refresh)
    with tx() as conn:
        conn.execute(
            "update psn_accounts set status='linked', credentials_enc=%s, online_id='AdminOnline459', account_id='100200300' where id=%s",
            (cipher_blob, aid),
        )

    caplog.set_level(logging.DEBUG)

    # 2. GET /admin/psn-accounts (admin e operator)
    admin_list = admin.get('/admin/psn-accounts')
    assert admin_list.status_code == 200
    _assert_no_secrets_in_response(admin_list, secrets)
    row_admin = next(item for item in admin_list.json() if item['id'] == aid)
    assert not {'credentials_enc', 'access_token', 'refresh_token', 'outbound_token_enc'}.intersection(row_admin)
    assert row_admin['label'] == 'Conta Admin 459'
    assert row_admin['online_id'] == 'AdminOnline459'

    op_list = operator.get('/admin/psn-accounts')
    assert op_list.status_code == 200
    _assert_no_secrets_in_response(op_list, secrets)
    row_op = next(item for item in op_list.json() if item['id'] == aid)
    assert not {'credentials_enc', 'access_token', 'refresh_token', 'outbound_token_enc'}.intersection(row_op)

    # 3. PATCH /admin/psn-accounts/{id} (alteracao de rotulo sem chamada ao agente, enquanto credentials_enc existe no banco)
    patched_label = admin.patch(f'/admin/psn-accounts/{aid}', json={'label': 'Conta Renomeada 459'})
    assert patched_label.status_code == 200, patched_label.text
    _assert_public_account_payload(patched_label.json())
    _assert_no_secrets_in_response(patched_label, secrets)
    assert patched_label.json()['label'] == 'Conta Renomeada 459'

    # 4. PATCH /admin/psn-accounts/{id} (alteracao de status com agente)
    monkeypatch.setattr(psn_accounts, '_send_agent', lambda *a, **kw: {'ok': True})
    patched_status = admin.patch(f'/admin/psn-accounts/{aid}', json={'status': 'disabled'})
    assert patched_status.status_code == 200, patched_status.text
    _assert_public_account_payload(patched_status.json())
    _assert_no_secrets_in_response(patched_status, secrets)
    assert patched_status.json()['status'] == 'disabled'

    # Reativa para testar login/finish via agente
    patched_enable = admin.patch(f'/admin/psn-accounts/{aid}', json={'status': 'pending'})
    assert patched_enable.status_code == 200, patched_enable.text
    _assert_public_account_payload(patched_enable.json())
    _assert_no_secrets_in_response(patched_enable, secrets)

    # 5. POST /admin/psn-accounts/{id}/login/finish (caminho do agente)
    monkeypatch.setattr(
        psn_accounts,
        '_send_agent',
        lambda *a, **kw: {'ok': True, 'account': {'online_id': 'AdminFinal459', 'account_id': '987654321'}},
    )
    finished = admin.post(
        f'/admin/psn-accounts/{aid}/login/finish',
        json={'redirect_url': f'{psn_oauth.REDIRECT}?code=sintetico459'},
    )
    assert finished.status_code == 200, finished.text
    _assert_public_account_payload(finished.json())
    _assert_no_secrets_in_response(finished, secrets)
    assert finished.json()['status'] == 'linked'
    assert finished.json()['online_id'] == 'AdminFinal459'

    # 6. POST /admin/psn-accounts/{id}/recover (com credentials_enc novamente presente no banco)
    with tx() as conn:
        conn.execute('update psn_accounts set credentials_enc=%s where id=%s', (cipher_blob, aid))
    recovered = admin.post(f'/admin/psn-accounts/{aid}/recover')
    assert recovered.status_code == 200, recovered.text
    _assert_public_account_payload(recovered.json()['account'])
    _assert_no_secrets_in_response(recovered, secrets)

    # 7. GET /admin/audit?table_name=psn_accounts e logs de aplicacao nao vazam credenciais
    audit_res = admin.get('/admin/audit', params={'table_name': 'psn_accounts'})
    assert audit_res.status_code == 200, audit_res.text
    _assert_no_secrets_in_response(audit_res, secrets)
    for entry in audit_res.json():
        for bucket in (entry.get('old_data'), entry.get('new_data'), entry.get('details')):
            if isinstance(bucket, dict) and bucket.get('credentials_enc') is not None:
                assert bucket['credentials_enc'] == '[REDACTED]'

    for secret in secrets:
        assert secret not in caplog.text


def test_owner_psn_flow_and_server_login_never_expose_credentials_enc(monkeypatch, caplog):
    admin, _ = admin_api('admin_owner_c459')
    owner_api, owner_user = _make_owner('dono_card459')

    # 1. POST /owner/psn-accounts (sem agente, login pelo servidor)
    created = owner_api.post('/owner/psn-accounts', json={'label': 'Conta Dono 459'})
    assert created.status_code == 201, created.text
    acc = created.json()
    aid = acc['id']
    assert set(acc) == {'id', 'label', 'status'}
    assert 'credentials_enc' not in acc

    # 2. Login Sony pelo servidor (grava credentials_enc real no banco descartavel)
    assert owner_api.post(f'/owner/psn-accounts/{aid}/login/start').status_code == 200
    raw_access = 'at-owner-459-secreto'
    raw_refresh = 'rt-owner-459-secreto'
    monkeypatch.setattr(
        psn_oauth,
        'login',
        lambda url: (
            {'access_token': raw_access, 'refresh_token': raw_refresh, 'expires_at': 1893456000},
            {'online_id': 'DonoOnline459', 'account_id': '555666777'},
        ),
    )

    caplog.set_level(logging.DEBUG)

    # Chamada HTTP do portal do proprietario
    finished = owner_api.post(
        f'/owner/psn-accounts/{aid}/login/finish',
        json={'redirect_url': f'{psn_oauth.REDIRECT}?code=owner459'},
    )
    assert finished.status_code == 200, finished.text
    assert finished.json() == {'id': aid, 'label': 'Conta Dono 459', 'status': 'linked', 'online_id': 'DonoOnline459'}

    # Confirma que a credencial cifrada foi gravada no banco
    with tx() as conn:
        db_row = one(conn, 'select credentials_enc from psn_accounts where id=%s', (aid,))
    assert db_row and db_row['credentials_enc']
    cipher_blob = db_row['credentials_enc']
    secrets = (cipher_blob, raw_access, raw_refresh)
    _assert_no_secrets_in_response(finished, secrets)

    # Chamada direta ao servico finish_account_login (ramo servidor) tambem nunca devolve credentials_enc
    assert owner_api.post(f'/owner/psn-accounts/{aid}/login/start').status_code == 200
    service_result = psn_accounts.finish_account_login(
        uuid.UUID(aid),
        psn_accounts.FinishLogin(redirect_url=f'{psn_oauth.REDIRECT}?code=owner459b'),
        owner_user_id=str(owner_user['id']),
    )
    _assert_public_account_payload(service_result)
    with tx() as conn:
        db_row2 = one(conn, 'select credentials_enc from psn_accounts where id=%s', (aid,))
    cipher_blob2 = db_row2['credentials_enc']
    secrets = (cipher_blob, cipher_blob2, raw_access, raw_refresh)
    for secret in secrets:
        assert secret not in json.dumps(service_result)

    # 3. GET /owner/psn-accounts
    owner_list = owner_api.get('/owner/psn-accounts')
    assert owner_list.status_code == 200
    _assert_no_secrets_in_response(owner_list, secrets)
    listed_owner = next(item for item in owner_list.json() if item['id'] == aid)
    assert not {'credentials_enc', 'access_token', 'refresh_token'}.intersection(listed_owner)
    assert listed_owner['online_id'] == 'DonoOnline459'

    # 4. Admin PATCH na conta do proprietario (que possui credentials_enc no banco!)
    admin_patch = admin.patch(f'/admin/psn-accounts/{aid}', json={'label': 'Conta Dono Editada'})
    assert admin_patch.status_code == 200, admin_patch.text
    _assert_public_account_payload(admin_patch.json())
    _assert_no_secrets_in_response(admin_patch, secrets)
    assert admin_patch.json()['label'] == 'Conta Dono Editada'

    # 5. GET /admin/psn-accounts e GET /admin/owner-reviews e GET /admin/audit
    admin_list = admin.get('/admin/psn-accounts')
    assert admin_list.status_code == 200
    _assert_no_secrets_in_response(admin_list, secrets)

    owner_reviews = admin.get('/admin/owner-reviews')
    assert owner_reviews.status_code == 200
    _assert_no_secrets_in_response(owner_reviews, secrets)

    audit_res = admin.get('/admin/audit', params={'table_name': 'psn_accounts'})
    assert audit_res.status_code == 200
    _assert_no_secrets_in_response(audit_res, secrets)

    for secret in secrets:
        assert secret not in caplog.text
