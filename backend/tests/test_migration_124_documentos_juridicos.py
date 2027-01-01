"""Card 478: testes da migração 124 em PostgreSQL descartável (nunca usa banco de produção)."""
import re
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
import pytest
from psycopg import sql
from psycopg.types.json import Jsonb

from app import migrate
from app.core.db import one, tx
from app.main import app
from app.services import legal, owner_terms
from conftest import TEST_DB, assert_safe_test_database, enrollment_payload, login, make_user

MIGRATION = migrate.MIGRATIONS_DIR / '124_documentos_juridicos_publicados.sql'


def _isolated_db(monkeypatch):
    """Cria banco descartável local com todas as migrações anteriores à 124 já aplicadas."""
    assert_safe_test_database(TEST_DB)
    dbname = 'card478_m124_' + uuid4().hex[:12]
    with psycopg.connect(TEST_DB, autocommit=True) as admin:
        admin.execute(sql.SQL('create database {}').format(sql.Identifier(dbname)))
    dsn = psycopg.conninfo.make_conninfo(TEST_DB, dbname=dbname)
    files = migrate._files()
    with monkeypatch.context() as patch:
        patch.setattr(migrate, '_files', lambda: [p for p in files if p.name < MIGRATION.name])
        migrate.migrate(dsn, verbose=False)
    return dbname, dsn


def _run_up_to_124(monkeypatch, dsn: str):
    files = migrate._files()
    with monkeypatch.context() as patch:
        patch.setattr(migrate, '_files', lambda: [p for p in files if p.name <= MIGRATION.name])
        return migrate.migrate(dsn, verbose=False)


def _drop_db(dbname: str):
    with psycopg.connect(TEST_DB, autocommit=True) as admin:
        admin.execute(sql.SQL('drop database if exists {} with (force)').format(sql.Identifier(dbname)))


def test_migration_124_publishes_all_four_documents_preserves_history_and_keeps_checkout_off(monkeypatch):
    """Simula produção pós-122: terms/cancellation 1.0, owner_terms 2.2, privacy 1.1, MEL-0015-v2 desligado e aceites históricos."""
    dbname, dsn = _isolated_db(monkeypatch)
    try:
        with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
            uid = conn.execute(
                "insert into users(full_name, username, email, password_hash) values ('Titular Teste', 'titular124', 'titular124@exemplo.com', 'hash') returning id"
            ).fetchone()['id']
            p_terms10 = conn.execute("select id from policy_documents where kind='terms' and version='1.0'").fetchone()['id']
            p_cancel10 = conn.execute("select id from policy_documents where kind='cancellation' and version='1.0'").fetchone()['id']
            p_owner22 = conn.execute("select id from policy_documents where kind='owner_terms' and version='2.2'").fetchone()['id']
            p_priv11 = conn.execute("select id from policy_documents where kind='privacy' and version='1.1'").fetchone()['id']
            for pid, ctx in ((p_terms10, 'signup'), (p_cancel10, 'checkout'), (p_owner22, 'owner_enrollment'), (p_priv11, 'signup')):
                conn.execute("insert into policy_acceptances(user_id, policy_id, context) values (%s, %s, %s)", (uid, pid, ctx))
            conn.execute("insert into global_settings(key, value) values ('company_document', '\"123.456.789-01\"'::jsonb) on conflict(key) do update set value=excluded.value")
            conn.execute("insert into global_settings(key, value) values ('company_address', '\"Rua Ficticia, 10, Fortaleza/CE\"'::jsonb) on conflict(key) do update set value=excluded.value")
            conn.execute("insert into global_settings(key, value) values ('checkout_connection_consent_enabled', 'false'::jsonb) on conflict(key) do update set value=excluded.value")
            conn.commit()

        applied = _run_up_to_124(monkeypatch, dsn)
        assert MIGRATION.name in applied
        assert _run_up_to_124(monkeypatch, dsn) == []

        with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
            expected = {'terms': '2.0', 'cancellation': '2.0', 'owner_terms': '2.3', 'privacy': '1.2'}
            current_docs = {}
            for kind, version in expected.items():
                rows = conn.execute(
                    'select id, kind, version, title, body, is_current, requires_legal_review, published_at '
                    'from policy_documents where kind=%s and is_current',
                    (kind,),
                ).fetchall()
                assert len(rows) == 1, f'Esperava exatamente 1 vigente para {kind}'
                doc = rows[0]
                assert doc['version'] == version
                assert doc['requires_legal_review'] is False
                assert doc['published_at'] is not None
                assert legal.unresolved_markers(doc['title']) + legal.unresolved_markers(doc['body']) == []
                rendered = legal.render(conn, doc['body'])
                assert not re.findall(r'\{[a-z0-9_]+\}', rendered), f'Marcador não renderizado em {kind}'
                assert 'com endereço em Rua Ficticia, 10, Fortaleza/CE' in rendered
                assert not re.search(r'inscrit[oa] no (CNPJ/)?CPF', rendered)  # card 530: CPF nunca publicado
                assert 'com sede em' not in rendered
                current_docs[kind] = doc

            # Termos de Uso 2.0 e Cancelamento 2.0
            assert '18 anos ou mais' in current_docs['terms']['body']
            assert 'exclusivamente por Pix' in current_docs['terms']['body']
            assert 'art. 49 do Código de Defesa do Consumidor' in current_docs['cancellation']['body']
            assert 'Mecanismo Especial de Devolução do Pix' in current_docs['cancellation']['body']

            # Termos do Proprietário 2.3: cupons (preço cheio), somente Pix (Card 473), cláusula 2 (2.1/2.2), suspensão em análise.
            obody = current_docs['owner_terms']['body']
            assert 'preço cheio cadastrado' in obody
            assert 'suportado integralmente pela parcela da Plataforma' in obody
            assert 'cupom integral' in obody
            assert 'exclusivamente por Pix' in obody
            assert 'obrigatório para publicar ou republicar consoles' in obody
            assert 'dados bancários já gravados antes da vigência desta regra apenas para regularização' in obody
            assert 'Durante o preparo informado e as sessões confirmadas' in obody
            assert 'O prazo de repasse fica suspenso enquanto houver incidente técnico' in obody

            # Política de Privacidade 1.2: PF (controlador), Pix + banco legado, Brevo/UE, access_records 6m, audit_logs, sem afirmação de ZDR.
            pbody = current_docs['privacy']['body']
            assert 'na qualidade de controlador,' in pbody
            assert 'Brevo (Sendinblue SAS' in pbody
            assert 'Resolução CD/ANPD nº 32/2026' in pbody
            assert 'Resolução CD/ANPD nº 19/2024' in pbody
            assert 'sa-east-1' in pbody
            assert 'access_records' in pbody
            assert 'expurgo automático contínuo' in pbody
            assert 'enquanto a rotina automática de retenção por classes estiver desativada' in pbody
            assert 'dados de conta bancária legados mantidos exclusivamente para regularização' in pbody
            assert 'Zero Data Retention' not in pbody
            assert 'ZDR' not in pbody
            assert 'Resend' not in pbody
            # MFA só onde o código exige: painel administrativo e vinculação PS App (portal do proprietário não exige).
            assert 'MFA) no acesso administrativo e na vinculação de console pela PS App' in pbody
            assert 'e de proprietários' not in pbody
            assert 'adota os termos de proteção de dados' not in pbody

            # MEL-0015-v2 e checkout_connection_consent_enabled permanecem desligados.
            mel = conn.execute("select is_current, requires_legal_review from policy_documents where kind='cancellation' and version='MEL-0015-v2'").fetchone()
            assert mel['is_current'] is False and mel['requires_legal_review'] is True
            gs = {r['key']: r['value'] for r in conn.execute(
                "select key, value from global_settings where key in ('checkout_connection_consent_enabled','owner_terms_v21_enabled')"
            ).fetchall()}
            assert gs['checkout_connection_consent_enabled'] is False
            assert gs['owner_terms_v21_enabled'] is False

            # Versões anteriores e todos os aceites históricos preservados.
            for kind, old_v in (('terms', '1.0'), ('cancellation', '1.0'), ('owner_terms', '2.2'), ('privacy', '1.1')):
                row = conn.execute('select is_current from policy_documents where kind=%s and version=%s', (kind, old_v)).fetchone()
                assert row is not None and row['is_current'] is False
            assert conn.execute('select count(*) n from policy_acceptances where user_id=%s', (uid,)).fetchone()['n'] == 4
    finally:
        _drop_db(dbname)


def test_migration_124_preserves_existing_valid_supplier_settings(monkeypatch):
    """Se company_legal_name e support_email já forem válidos, a migração 124 não os sobrescreve."""
    dbname, dsn = _isolated_db(monkeypatch)
    try:
        with psycopg.connect(dsn) as conn:
            conn.execute("insert into global_settings(key, value) values ('company_legal_name', %s) on conflict(key) do update set value=excluded.value", (Jsonb('Operador Civil Exemplo'),))
            conn.execute("insert into global_settings(key, value) values ('support_email', %s) on conflict(key) do update set value=excluded.value", (Jsonb('atendimento@exemplo.com.br'),))
            conn.commit()
        _run_up_to_124(monkeypatch, dsn)
        with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
            gs = {r['key']: r['value'] for r in conn.execute("select key, value from global_settings where key in ('company_legal_name','support_email')").fetchall()}
            assert gs['company_legal_name'] == 'Operador Civil Exemplo'
            assert gs['support_email'] == 'atendimento@exemplo.com.br'
    finally:
        _drop_db(dbname)


@pytest.mark.parametrize('bad_key,bad_value', [
    ('company_legal_name', 'AB'),
    ('support_email', 'email-invalido'),
])
def test_migration_124_fails_atomically_on_invalid_settings(monkeypatch, bad_key, bad_value):
    """Se houver parâmetro inválido, a migração 124 falha atomicamente sem trocar nenhum documento vigente."""
    dbname, dsn = _isolated_db(monkeypatch)
    try:
        with psycopg.connect(dsn) as conn:
            conn.execute("insert into global_settings(key, value) values (%s, %s) on conflict(key) do update set value=excluded.value", (bad_key, Jsonb(bad_value)))
            conn.commit()
        with pytest.raises(psycopg.errors.RaiseException):
            _run_up_to_124(monkeypatch, dsn)
        with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
            assert conn.execute("select version from policy_documents where kind='terms' and is_current").fetchone()['version'] == '1.0'
            assert conn.execute("select version from policy_documents where kind='cancellation' and is_current").fetchone()['version'] == '1.0'
            assert conn.execute("select version from policy_documents where kind='owner_terms' and is_current").fetchone()['version'] == '2.2'
            assert conn.execute("select version from policy_documents where kind='privacy' and is_current").fetchone()['version'] == '1.1'
            assert conn.execute("select count(*) n from schema_migrations where version=%s", (MIGRATION.name,)).fetchone()['n'] == 0
    finally:
        _drop_db(dbname)


def test_runtime_serves_124_documents_and_allows_owner_enrollment(world):
    """Em execução, a API serve terms 2.0, cancellation 2.0, owner_terms 2.3 e privacy 1.3 (card 601: 1.2 mais a seção de candidatos), mantendo adesão funcional."""
    with tx() as conn:
        conn.execute("insert into global_settings(key, value) values ('company_legal_name', '\"Time de Fora\"'::jsonb) on conflict(key) do update set value=excluded.value")
        conn.execute("insert into global_settings(key, value) values ('company_document', '\"123.456.789-01\"'::jsonb) on conflict(key) do update set value=excluded.value")
        conn.execute("insert into global_settings(key, value) values ('company_address', '\"Rua Ficticia, 10, Fortaleza/CE\"'::jsonb) on conflict(key) do update set value=excluded.value")
        conn.execute("insert into global_settings(key, value) values ('support_email', '\"suporte@timedefora.com.br\"'::jsonb) on conflict(key) do update set value=excluded.value")
        assert owner_terms.document(conn)['version'] == '2.3'
        assert one(conn, "select version from policy_documents where kind='privacy' and is_current")['version'] == '1.3'

    pub = TestClient(app)
    user = make_user('dono_v23_card478')
    api = login(user)
    for kind, expected_ver in (('terms', '2.0'), ('cancellation', '2.0'), ('owner_terms', '2.3'), ('privacy', '1.3')):
        # Card 667: o termo do proprietário não tem rota pública; vem da rota logada de adesão.
        res = api.get('/owner/program-terms') if kind == 'owner_terms' else pub.get(f'/policies/{kind}')
        assert res.status_code == 200, res.text
        payload = res.json()
        assert payload['version'] == expected_ver
        assert 'com endereço em Rua Ficticia, 10, Fortaleza/CE' in payload['body']
        assert 'com sede em' not in payload['body']

    terms = api.get('/owner/program-terms').json()
    assert terms['version'] == '2.3'
    assert 'preço cheio cadastrado' in terms['body']
    assert 'exclusivamente por Pix' in terms['body']
    res = api.post('/owner/self-enroll', json=enrollment_payload(terms))
    assert res.status_code == 200, res.text
