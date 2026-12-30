"""Card 473: testes da migração 122 em PostgreSQL descartável (nunca usa banco de produção)."""
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.types.json import Jsonb

from app import migrate
from app.core.db import one, tx
from app.services import legal, owner_terms
from conftest import TEST_DB, assert_safe_test_database, enrollment_payload, login, make_user

MIGRATION = migrate.MIGRATIONS_DIR / '122_termos_so_pix.sql'


def _isolated_db(monkeypatch):
    """Cria banco descartável local com todas as migrações anteriores à 122 já aplicadas."""
    assert_safe_test_database(TEST_DB)
    dbname = 'card473_m122_' + uuid4().hex[:12]
    with psycopg.connect(TEST_DB, autocommit=True) as admin:
        admin.execute(sql.SQL('create database {}').format(sql.Identifier(dbname)))
    dsn = psycopg.conninfo.make_conninfo(TEST_DB, dbname=dbname)
    files = migrate._files()
    with monkeypatch.context() as patch:
        patch.setattr(migrate, '_files', lambda: [p for p in files if p.name < MIGRATION.name])
        migrate.migrate(dsn, verbose=False)
    return dbname, dsn


def _drop_db(dbname: str):
    with psycopg.connect(TEST_DB, autocommit=True) as admin:
        admin.execute(sql.SQL('drop database if exists {} with (force)').format(sql.Identifier(dbname)))


def _run_up_to_122(monkeypatch, dsn: str):
    files = migrate._files()
    with monkeypatch.context() as patch:
        patch.setattr(migrate, '_files', lambda: [p for p in files if p.name <= MIGRATION.name])
        return migrate.migrate(dsn, verbose=False)


def test_migration_122_publishes_versions_fills_defaults_and_preserves_history(monkeypatch):
    """Simula produção: 2.0/1.0 vigentes + v21 ligada + aceites antigos + company_legal_name vazio + support_email noreply."""
    dbname, dsn = _isolated_db(monkeypatch)
    try:
        with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
            uid = conn.execute(
                "insert into users(full_name, username, email, password_hash) values ('Dono Teste', 'dono122', 'dono122@exemplo.com', 'hash') returning id"
            ).fetchone()['id']
            p_owner20 = conn.execute("select id from policy_documents where kind='owner_terms' and version='2.0'").fetchone()['id']
            p_owner21 = conn.execute("select id from policy_documents where kind='owner_terms' and version='2.1'").fetchone()['id']
            p_priv10 = conn.execute("select id from policy_documents where kind='privacy' and version='1.0'").fetchone()['id']
            conn.execute("update policy_documents set requires_legal_review=false where id=%s", (p_owner21,))
            conn.execute("insert into policy_acceptances(user_id, policy_id, context) values (%s, %s, 'owner_enrollment')", (uid, p_owner20))
            conn.execute("insert into policy_acceptances(user_id, policy_id, context) values (%s, %s, 'signup')", (uid, p_priv10))
            conn.execute("insert into global_settings(key, value) values ('owner_terms_v21_enabled', 'true'::jsonb) on conflict(key) do update set value=excluded.value")
            conn.execute("insert into global_settings(key, value) values ('support_email', '\"nao-responda@timedefora.com.br\"'::jsonb) on conflict(key) do update set value=excluded.value")
            conn.commit()

        applied = _run_up_to_122(monkeypatch, dsn)
        assert MIGRATION.name in applied
        assert _run_up_to_122(monkeypatch, dsn) == []

        with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
            cur_owner = conn.execute("select version, title, body, is_current, requires_legal_review, published_at from policy_documents where kind='owner_terms' and is_current").fetchall()
            cur_priv = conn.execute("select version, title, body, is_current, requires_legal_review, published_at from policy_documents where kind='privacy' and is_current").fetchall()
            assert len(cur_owner) == 1 and cur_owner[0]['version'] == '2.2'
            assert cur_owner[0]['requires_legal_review'] is False and cur_owner[0]['published_at'] is not None
            assert len(cur_priv) == 1 and cur_priv[0]['version'] == '1.1'
            assert cur_priv[0]['requires_legal_review'] is False and cur_priv[0]['published_at'] is not None

            # Cláusula 2 ampliada da 2.1 + cláusula 4 somente Pix sem dizer manual nem automático.
            body = cur_owner[0]['body']
            assert 'Durante os horários vendidos e durante o preparo de cada reserva' in body
            assert 'O repasse é processado pela Plataforma por Pix' in body
            assert '{prazo_repasse}' in body
            assert 'obrigatório para publicar ou republicar consoles' in body
            clause4 = body.split('## 4. Repasse dos valores')[1].split('## 5.')[0]
            assert 'manual' not in clause4.lower()
            assert 'automátic' not in clause4.lower()
            assert 'automatic' not in clause4.lower()
            assert legal.unresolved_markers(cur_owner[0]['title']) + legal.unresolved_markers(body) == []

            # Privacidade 1.1: Pix + dados bancários legados preservados para regularização.
            pbody = cur_priv[0]['body']
            assert 'chave Pix' in pbody
            assert 'dados de conta bancária legados mantidos para regularização' in pbody
            assert legal.unresolved_markers(cur_priv[0]['title']) + legal.unresolved_markers(pbody) == []

            # Parâmetros atualizados atomicamente.
            gs = {r['key']: r['value'] for r in conn.execute("select key, value from global_settings where key in ('owner_terms_v21_enabled','company_legal_name','support_email')").fetchall()}
            assert gs['owner_terms_v21_enabled'] is False
            assert gs['company_legal_name'] == 'Time de Fora'
            assert gs['support_email'] == 'suporte@timedefora.com.br'

            # Versões anteriores e aceites históricos preservados.
            assert conn.execute("select is_current from policy_documents where kind='owner_terms' and version='2.0'").fetchone()['is_current'] is False
            assert conn.execute("select is_current from policy_documents where kind='privacy' and version='1.0'").fetchone()['is_current'] is False
            assert conn.execute("select count(*) n from policy_acceptances where user_id=%s", (uid,)).fetchone()['n'] == 2
    finally:
        _drop_db(dbname)


def test_migration_122_preserves_existing_valid_supplier_settings(monkeypatch):
    """Se company_legal_name e support_email já estiverem preenchidos com valores válidos, não sobrescreve."""
    dbname, dsn = _isolated_db(monkeypatch)
    try:
        with psycopg.connect(dsn) as conn:
            conn.execute("insert into global_settings(key, value) values ('company_legal_name', %s)", (Jsonb('Operadora Real Ltda.'),))
            conn.execute("insert into global_settings(key, value) values ('support_email', %s)", (Jsonb('atendimento@operadora.com.br'),))
            conn.commit()
        _run_up_to_122(monkeypatch, dsn)
        with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
            gs = {r['key']: r['value'] for r in conn.execute("select key, value from global_settings where key in ('company_legal_name','support_email')").fetchall()}
            assert gs['company_legal_name'] == 'Operadora Real Ltda.'
            assert gs['support_email'] == 'atendimento@operadora.com.br'
    finally:
        _drop_db(dbname)


@pytest.mark.parametrize('bad_key,bad_value', [
    ('company_legal_name', 'AB'),
    ('support_email', 'email-invalido'),
])
def test_migration_122_fails_atomically_on_invalid_settings(monkeypatch, bad_key, bad_value):
    """Se um parâmetro tiver valor inválido, a migração falha sem alterar documentos, flags ou schema_migrations."""
    dbname, dsn = _isolated_db(monkeypatch)
    try:
        with psycopg.connect(dsn) as conn:
            conn.execute("insert into global_settings(key, value) values ('owner_terms_v21_enabled', 'true'::jsonb) on conflict(key) do update set value=excluded.value")
            conn.execute("insert into global_settings(key, value) values (%s, %s) on conflict(key) do update set value=excluded.value", (bad_key, Jsonb(bad_value)))
            conn.commit()
        with pytest.raises(psycopg.errors.RaiseException):
            _run_up_to_122(monkeypatch, dsn)
        with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
            assert conn.execute("select version from policy_documents where kind='owner_terms' and is_current").fetchone()['version'] == '2.0'
            assert conn.execute("select version from policy_documents where kind='privacy' and is_current").fetchone()['version'] == '1.0'
            assert conn.execute("select value from global_settings where key='owner_terms_v21_enabled'").fetchone()['value'] is True
            assert conn.execute("select count(*) n from schema_migrations where version=%s", (MIGRATION.name,)).fetchone()['n'] == 0
    finally:
        _drop_db(dbname)


def test_runtime_serves_22_and_11_and_allows_owner_enrollment_with_provisional_name(world):
    """Em execução, a API serve as versões vigentes mais recentes (preservando 2.2/1.1) e permite aceite com nome provisório."""
    with tx() as conn:
        conn.execute("insert into global_settings(key, value) values ('company_legal_name', '\"Time de Fora\"'::jsonb) on conflict(key) do update set value=excluded.value")
        conn.execute("insert into global_settings(key, value) values ('support_email', '\"suporte@timedefora.com.br\"'::jsonb) on conflict(key) do update set value=excluded.value")
        assert one(conn, "select 1 from policy_documents where kind='owner_terms' and version='2.2'") is not None
        assert one(conn, "select 1 from policy_documents where kind='privacy' and version='1.1'") is not None
        doc = owner_terms.document(conn)
        assert doc['version'] == '2.3'
        priv = one(conn, "select version from policy_documents where kind='privacy' and is_current")
        assert priv['version'] == '1.3'    # card 601: 1.2 mais a seção de candidatos
    user = make_user('dono_v22_provisorio')
    api = login(user)
    terms = api.get('/owner/program-terms').json()
    assert terms['version'] == '2.3'
    assert 'Time de Fora' in terms['body']
    assert 'suporte@timedefora.com.br' in terms['body']
    assert 'exclusivamente por Pix' in terms['body']
    res = api.post('/owner/self-enroll', json=enrollment_payload(terms))
    assert res.status_code == 200, res.text
