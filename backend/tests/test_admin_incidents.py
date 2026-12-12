"""BUG-286: validação de kind em POST /admin/incidents (422 em vez de 500)."""
from app.core.db import one, tx
from tests.conftest import Api, admin_api, login, make_user

VALID_KINDS = (
    'console_failure',
    'stream_failure',
    'agent_offline',
    'platform_delay',
    'other',
)


def test_create_incident_rejects_invalid_kind_with_422_and_accepts_valid_kinds(world):
    anon = Api()
    anon_resp = anon.post('/admin/incidents', json={'kind': 'other', 'description': 'Teste sem sessão.'})
    assert anon_resp.status_code == 401

    cli = login(make_user('cli_inc_val', roles=('client',)))
    cli_resp = cli.post('/admin/incidents', json={'kind': 'other', 'description': 'Teste sem permissão.'})
    assert cli_resp.status_code == 403

    op, _ = admin_api('op_inc_val', 'operator')
    console_id = str(world['console']['id'])

    for invalid_kind in ('kind_inexistente', '', 'CONSOLE_FAILURE', None):
        bad = op.post('/admin/incidents', json={
            'console_id': console_id,
            'kind': invalid_kind,
            'description': 'Tentativa com kind inválido.',
        })
        assert bad.status_code == 422, f'Esperado 422 para kind={invalid_kind!r}, recebido {bad.status_code}: {bad.text}'
        body = bad.json()
        assert body['code'] == 'validation_error'
        assert body['fields'] == {'kind': 'Valor inválido.'}
        lowered = bad.text.lower()
        for leaked in ('internal_error', 'service_incidents', 'psycopg', 'traceback', 'request_id'):
            assert leaked not in lowered

    with tx() as conn:
        assert one(conn, 'select count(*) n from service_incidents')['n'] == 0

    for valid_kind in VALID_KINDS:
        ok = op.post('/admin/incidents', json={
            'console_id': console_id,
            'kind': valid_kind,
            'description': f'Incidente válido para {valid_kind}.',
        })
        assert ok.status_code == 201, ok.text
        assert ok.json()['kind'] == valid_kind

    default_ok = op.post('/admin/incidents', json={
        'console_id': console_id,
        'description': 'Incidente válido com kind omitido.',
    })
    assert default_ok.status_code == 201, default_ok.text
    assert default_ok.json()['kind'] == 'other'
