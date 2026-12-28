"""Card 582: testes da migração 132 (MEL-0015-v3), isolamento do cancelamento, checkout e toggle superadmin."""
import re
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from app import migrate
from app.core.db import all_, one, tx
from app.services import legal
from conftest import TEST_DB, admin_api, assert_safe_test_database, at, login, make_user, reserve

MIGRATION = migrate.MIGRATIONS_DIR / '132_termo_sessao_psn_save.sql'

SUPPLIER_SETTINGS = {
    'company_legal_name': 'Operador Exemplo Civil',
    'company_document': '123.456.789-01',
    'company_address': 'Rua Ficticia, 100, Fortaleza/CE',
    'support_email': 'suporte@timedefora.com.br',
}


def _isolated_db(monkeypatch):
    """Cria banco descartável local com todas as migrações anteriores à 132 já aplicadas."""
    assert_safe_test_database(TEST_DB)
    dbname = 'card582_m132_' + uuid4().hex[:12]
    with psycopg.connect(TEST_DB, autocommit=True) as admin:
        admin.execute(sql.SQL('create database {}').format(sql.Identifier(dbname)))
    dsn = psycopg.conninfo.make_conninfo(TEST_DB, dbname=dbname)
    files = migrate._files()
    with monkeypatch.context() as patch:
        patch.setattr(migrate, '_files', lambda: [p for p in files if p.name < MIGRATION.name])
        migrate.migrate(dsn, verbose=False)
    return dbname, dsn


def _run_up_to_132(monkeypatch, dsn: str):
    files = migrate._files()
    with monkeypatch.context() as patch:
        patch.setattr(migrate, '_files', lambda: [p for p in files if p.name <= MIGRATION.name])
        return migrate.migrate(dsn, verbose=False)


def _drop_db(dbname: str):
    with psycopg.connect(TEST_DB, autocommit=True) as admin:
        admin.execute(sql.SQL('drop database if exists {} with (force)').format(sql.Identifier(dbname)))


def _seed_supplier_settings():
    with tx() as conn:
        for key, value in SUPPLIER_SETTINGS.items():
            conn.execute(
                'insert into global_settings(key, value) values (%s, %s) '
                'on conflict (key) do update set value=excluded.value',
                (key, Jsonb(value)),
            )


def test_migration_132_inserts_mel0015_v3_idempotently_preserves_history_and_keeps_consent_off(monkeypatch):
    """Migração 132 é idempotente, insere MEL-0015-v3 sem tocar v1/v2/aceites e mantém consentimento desligado."""
    assert MIGRATION.exists(), f'Migração ausente: {MIGRATION}'
    dbname, dsn = _isolated_db(monkeypatch)
    try:
        with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
            uid = conn.execute(
                "insert into users(full_name, username, email, password_hash) "
                "values ('Jogador 582', 'jogador582', 'jogador582@exemplo.com', 'hash') returning id"
            ).fetchone()['id']
            v1_before = conn.execute(
                "select id, title, body, is_current, requires_legal_review, published_at "
                "from policy_documents where kind='cancellation' and version='MEL-0015-v1-minuta'"
            ).fetchone()
            v2_before = conn.execute(
                "select id, title, body, is_current, requires_legal_review, published_at "
                "from policy_documents where kind='cancellation' and version='MEL-0015-v2'"
            ).fetchone()
            cancel20_before = conn.execute(
                "select id, title, body, is_current, requires_legal_review "
                "from policy_documents where kind='cancellation' and version='2.0'"
            ).fetchone()
            assert v1_before and v2_before and cancel20_before
            for pid in (v1_before['id'], v2_before['id'], cancel20_before['id']):
                conn.execute(
                    "insert into policy_acceptances(user_id, policy_id, context) values (%s, %s, 'checkout')",
                    (uid, pid),
                )
            for key, value in SUPPLIER_SETTINGS.items():
                conn.execute(
                    'insert into global_settings(key, value) values (%s, %s) '
                    'on conflict (key) do update set value=excluded.value',
                    (key, Jsonb(value)),
                )
            conn.commit()

        applied = _run_up_to_132(monkeypatch, dsn)
        assert MIGRATION.name in applied
        assert _run_up_to_132(monkeypatch, dsn) == []

        # Reexecução direta do SQL também deve ser idempotente e não alterar nada.
        with psycopg.connect(dsn) as conn:
            conn.execute(MIGRATION.read_text(encoding='utf-8'))
            conn.commit()

        with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
            v3 = conn.execute(
                "select id, kind, version, title, body, is_current, requires_legal_review, published_at "
                "from policy_documents where kind='cancellation' and version='MEL-0015-v3'"
            ).fetchone()
            assert v3 is not None
            assert v3['title'] == 'Regras da Sessão, Conexão e Pagamento'
            assert v3['is_current'] is False
            assert v3['requires_legal_review'] is False
            assert v3['published_at'] is not None
            assert legal.unresolved_markers(v3['title']) + legal.unresolved_markers(v3['body']) == []

            rendered = legal.render(conn, v3['body'])
            assert not re.findall(r'\{[a-z0-9_]+\}', rendered), f'Marcador não renderizado: {rendered}'
            assert 'conta PlayStation Network (PSN) do proprietário do console' in rendered
            assert 'não pode fazer login, vincular ou utilizar sua própria conta PSN' in rendered
            assert 'Os jogos não ficam salvos para você' in rendered
            assert 'não são mantidos entre sessões' in rendered

            # Versões anteriores e política vigente de cancelamento permanecem intactas.
            v1_after = conn.execute(
                "select id, title, body, is_current, requires_legal_review, published_at "
                "from policy_documents where kind='cancellation' and version='MEL-0015-v1-minuta'"
            ).fetchone()
            v2_after = conn.execute(
                "select id, title, body, is_current, requires_legal_review, published_at "
                "from policy_documents where kind='cancellation' and version='MEL-0015-v2'"
            ).fetchone()
            cancel20_after = conn.execute(
                "select id, title, body, is_current, requires_legal_review "
                "from policy_documents where kind='cancellation' and version='2.0'"
            ).fetchone()
            assert v1_after == v1_before
            assert v2_after == v2_before
            assert cancel20_after == cancel20_before
            assert cancel20_after['is_current'] is True

            # Aceites históricos preservados.
            assert conn.execute(
                'select count(*) n from policy_acceptances where user_id=%s', (uid,)
            ).fetchone()['n'] == 3

            # Parâmetro aponta para MEL-0015-v3, mas o consentimento continua desligado.
            gs = {
                r['key']: r['value']
                for r in conn.execute(
                    "select key, value from global_settings "
                    "where key in ('checkout_connection_policy_version', 'checkout_connection_consent_enabled')"
                ).fetchall()
            }
            assert gs['checkout_connection_policy_version'] == 'MEL-0015-v3'
            assert gs['checkout_connection_consent_enabled'] is False
    finally:
        _drop_db(dbname)


def test_migration_132_does_not_overwrite_active_version_when_consent_already_enabled(monkeypatch):
    """Se checkout_connection_consent_enabled já estiver true em produção, a migração 132 cadastra v3 sem sobrescrever a versão ativa."""
    dbname, dsn = _isolated_db(monkeypatch)
    try:
        with psycopg.connect(dsn) as conn:
            conn.execute(
                "insert into global_settings(key, value) values ('checkout_connection_consent_enabled', 'true'::jsonb) "
                "on conflict (key) do update set value=excluded.value"
            )
            conn.execute(
                "insert into global_settings(key, value) values ('checkout_connection_policy_version', '\"MEL-0015-v2\"'::jsonb) "
                "on conflict (key) do update set value=excluded.value"
            )
            conn.commit()

        applied = _run_up_to_132(monkeypatch, dsn)
        assert MIGRATION.name in applied
        assert _run_up_to_132(monkeypatch, dsn) == []

        # Reexecução direta do SQL também preserva a versão ativa.
        with psycopg.connect(dsn) as conn:
            conn.execute(MIGRATION.read_text(encoding='utf-8'))
            conn.commit()

        with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
            v3 = conn.execute(
                "select version, is_current, requires_legal_review from policy_documents "
                "where kind='cancellation' and version='MEL-0015-v3'"
            ).fetchone()
            assert v3 is not None and v3['is_current'] is False and v3['requires_legal_review'] is False
            gs = {
                r['key']: r['value']
                for r in conn.execute(
                    "select key, value from global_settings "
                    "where key in ('checkout_connection_policy_version', 'checkout_connection_consent_enabled')"
                ).fetchall()
            }
            assert gs['checkout_connection_consent_enabled'] is True
            assert gs['checkout_connection_policy_version'] == 'MEL-0015-v2'
    finally:
        _drop_db(dbname)


def test_checkout_serves_mel0015_v3_records_evidence_rejects_old_version_and_isolates_cancellation(world, freeze):
    """GET /reservations/{rid} retorna MEL-0015-v3, checkout grava connection_evidence, recusa versão antiga (409) e isola cancellation_policy."""
    freeze(at(2, 8))
    _seed_supplier_settings()
    super_api, _ = admin_api('chefe582', role='superadmin')

    assert super_api.put(
        '/admin/settings/checkout_connection_policy_version',
        json={'value': 'MEL-0015-v3', 'reason': 'Card 582'},
    ).status_code == 200
    assert super_api.put(
        '/admin/settings/checkout_connection_consent_enabled',
        json={'value': True, 'reason': 'Card 582'},
    ).status_code == 200

    user = make_user('jogador_v3')
    api = login(user)
    res = reserve(api, world, 10)
    assert res.status_code == 201, res.text
    rid = res.json()['id']

    detail = api.get(f'/reservations/{rid}').json()
    policy = detail['connection_policy']
    assert policy is not None
    assert policy['version'].startswith('MEL-0015-v3:')
    assert policy['title'] == 'Regras da Sessão, Conexão e Pagamento'
    assert 'conta PlayStation Network (PSN) do proprietário do console' in policy['body']
    assert 'Os jogos não ficam salvos para você' in policy['body']
    assert '50 Mbps' in policy['body'] and '100 ms' in policy['body'] and '30 ms' in policy['body']
    assert detail['cancellation_policy']['version'] == '2.0'

    # Versões antigas ou ausência de aceite retornam HTTP 409.
    for bad in (
        None,
        {'accepted': True, 'version': 'MEL-0015-v1-minuta:antiga'},
        {'accepted': True, 'version': 'MEL-0015-v2:antiga'},
        {'accepted': False, 'version': policy['version']},
    ):
        resp = api.post(f'/reservations/{rid}/checkout', json={'method': 'pix', 'connection_consent': bad})
        assert resp.status_code == 409, resp.text
        assert resp.json()['code'] == 'connection_consent_required'

    # Aceite com a versão atual MEL-0015-v3 libera checkout e grava connection_evidence.
    checkout = api.post(
        f'/reservations/{rid}/checkout',
        json={
            'method': 'pix',
            'connection_consent': {
                'accepted': True,
                'version': policy['version'],
                'connection_test': {'status': 'good', 'download_mbps': 90, 'rtt_ms': 20, 'jitter_ms': 4, 'source': 'checkout'},
            },
        },
    )
    assert checkout.status_code == 200, checkout.text

    with tx() as conn:
        v3 = one(conn, "select id from policy_documents where kind='cancellation' and version='MEL-0015-v3'")
        rows = all_(conn, 'select * from policy_acceptances where reservation_id=%s order by accepted_at', (rid,))
        ev_rows = [row for row in rows if row['connection_evidence'] is not None]
        assert len(ev_rows) == 1
        assert ev_rows[0]['policy_id'] == v3['id']
        assert ev_rows[0]['context'] == 'checkout'
        assert ev_rows[0]['ip'] is None
        ev = ev_rows[0]['connection_evidence']
        assert ev['version'] == policy['version']
        assert ev['result'] == 'ok'
        assert ev['client_reported'] is True
        assert 'Os jogos não ficam salvos para você' in ev['body']

        # Defesa do filtro d.version not like 'MEL-0015-%%' em GET /reservations/{rid}:
        # usa data futura (2099-01-01) para garantir que vença o accepted_at real (now()) da 2.0
        # no ORDER BY accepted_at DESC; falha com o código antigo (not in v1/v2) e passa com o novo.
        conn.execute(
            "insert into policy_acceptances(user_id, reservation_id, policy_id, context, accepted_at, connection_evidence) "
            "values (%s, %s, %s, 'checkout', '2099-01-01T00:00:00Z'::timestamptz, null)",
            (user['id'], rid, v3['id']),
        )

    detail_after = api.get(f'/reservations/{rid}').json()
    assert detail_after['cancellation_policy']['version'] == '2.0'
    assert detail_after['connection_policy']['version'] == policy['version']


def test_checkout_connection_consent_toggle_superadmin_only(world, freeze):
    """Ligar/desligar checkout_connection_consent_enabled é restrito a superadmin."""
    freeze(at(2, 8))
    _seed_supplier_settings()
    regular_admin, _ = admin_api('admin582', role='admin')
    super_api, _ = admin_api('super582', role='superadmin')

    assert super_api.put(
        '/admin/settings/checkout_connection_policy_version',
        json={'value': 'MEL-0015-v3', 'reason': 'Card 582'},
    ).status_code == 200

    forbidden_resp = regular_admin.put(
        '/admin/settings/checkout_connection_consent_enabled',
        json={'value': True, 'reason': 'Tentativa admin comum'},
    )
    assert forbidden_resp.status_code == 403, forbidden_resp.text

    ok_on = super_api.put(
        '/admin/settings/checkout_connection_consent_enabled',
        json={'value': True, 'reason': 'Ativação superadmin'},
    )
    assert ok_on.status_code == 200, ok_on.text

    ok_off = super_api.put(
        '/admin/settings/checkout_connection_consent_enabled',
        json={'value': False, 'reason': 'Desativação superadmin'},
    )
    assert ok_off.status_code == 200, ok_off.text
