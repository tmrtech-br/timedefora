"""Infraestrutura de testes: banco PostgreSQL real (TEST_DATABASE_URL), migrations aplicadas do zero,
relógio do servidor controlável e cliente HTTP com cookies + CSRF."""
import os
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import psycopg
import pyotp
import pytest

from xdist_db import create_worker_database, worker_database_url

BASE_TEST_DB = os.getenv('TEST_DATABASE_URL', 'postgresql://postgres@/locaplay_test?host=/tmp')
# Com pytest-xdist (-n), cada worker tem o seu banco; sem ele, é o próprio TEST_DATABASE_URL.
TEST_DB = worker_database_url(BASE_TEST_DB, os.getenv('PYTEST_XDIST_WORKER'))


def assert_safe_test_database(url: str) -> None:
    """AUD-0035: a suíte apaga o schema public. Só roda em banco local cujo nome indique teste."""
    from psycopg.conninfo import conninfo_to_dict
    info = conninfo_to_dict(url)
    host = (info.get('host') or '').strip()
    local = host in ('', 'localhost', '127.0.0.1', '::1') or host.startswith('/')
    dbname = (info.get('dbname') or '').lower()
    if not local or 'test' not in dbname:
        raise RuntimeError('TEST_DATABASE_URL recusada: a suíte apaga o schema public e só roda em banco local '
                           '(localhost/127.0.0.1/socket) cujo nome contenha "test".')


assert_safe_test_database(TEST_DB)
assert_safe_test_database(BASE_TEST_DB)
# Somente neste processo de testes: permita que a função de relógio instalada
# abaixo preceda pg_catalog, inclusive nos triggers e nas conexões do pool.
os.environ['PGOPTIONS'] = os.environ.get('PGOPTIONS', '') + ' -c search_path=public,pg_catalog'
TEST_NOW = datetime.fromisoformat(os.getenv('TEST_CLOCK_UTC', '2026-12-02T00:00:00+00:00'))
if TEST_NOW.utcoffset() != timedelta(0):
    raise ValueError('TEST_CLOCK_UTC deve conter uma data/hora com fuso UTC explícito')
os.environ['DATABASE_URL'] = TEST_DB
os.environ.setdefault('APP_SECRET_KEY', 'test-secret-key-for-automated-tests-000000')
os.environ.setdefault('DELETION_EMAIL_HMAC_KEYS', '{"v1":"dedicated-deletion-key-for-tests-0105"}')
os.environ['RUN_WORKER'] = 'false'
os.environ.setdefault('CATALOG_CACHE_TTL_SECONDS', '0')   # testes escrevem e leem na hora (card 340 C)
os.environ.setdefault('PUBLIC_CACHE_TTL_SECONDS', '0')    # idem (card 537)
os.environ['PAYMENT_PROVIDER'] = 'simulated'
os.environ['EMAIL_PROVIDER'] = 'dev'
os.environ['MP_WEBHOOK_SECRET'] = 'whsec-test'
os.environ.setdefault('TITLE_CODE_LOOKUP_ENABLED', 'false')
os.environ.setdefault('TITLE_DESCRIPTION_TRANSLATION_ENABLED', 'false')

from fastapi.testclient import TestClient  # noqa: E402

from app import migrate, seed  # noqa: E402
from app.core import security, timeutil  # noqa: E402
from app.core.db import close_pool, get_pool, insert, one, tx  # noqa: E402
from app.core.deps import CSRF_COOKIE  # noqa: E402
from app.main import app  # noqa: E402

FORTALEZA = timeutil.TZ


def at(day: int, hour: int, minute: int = 0, month: int = 12, year: int = 2026) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=FORTALEZA)


def publish_absence_terms(published_at: datetime, *, superseded_at=None, scheduled_for=None) -> None:
    """Card 660: Termos do Streamer com a regra da comissão no não comparecimento, só como marco (não vigente)."""
    with tx() as conn:
        conn.execute('''insert into policy_documents(kind, version, title, body, is_current, published_at,
                superseded_at, scheduled_for, announced_at, replaces_id)
            values ('streamer_terms', 'teste-660', 'Termos de teste', %s, false, %s, %s, %s, %s,
                (select id from policy_documents where kind='streamer_terms' and is_current))''',
                     ('2.1. Você recebe 50% da comissão que receberia se a sessão tivesse ocorrido. '
                      'A regra se aplica a ausências encerradas após sua publicação.',
                      published_at, superseded_at, scheduled_for, published_at if scheduled_for else None))


@pytest.fixture(scope='session', autouse=True)
def database():
    create_worker_database(BASE_TEST_DB, TEST_DB)
    with psycopg.connect(TEST_DB, autocommit=True) as c:
        c.execute('drop schema if exists public cascade')
        c.execute('drop schema if exists extensions cascade')
        c.execute('create schema public')
    migrate.migrate(TEST_DB, verbose=False)
    # timeutil.set_now não alcança clock_timestamp() do PostgreSQL. Compartilhar
    # uma linha confirmada mantém leases/triggers no mesmo instante do Python,
    # inclusive quando um worker abre outra conexão durante uma chamada lenta.
    # Não substituímos pg_catalog.clock_timestamp nem alteramos migrations.
    with psycopg.connect(TEST_DB, autocommit=True) as c:
        c.execute('''create table public._test_clock (
            singleton boolean primary key check (singleton), instant timestamptz not null)''')
        c.execute('insert into public._test_clock values (true, %s)', (TEST_NOW,))
        c.execute('''create function public.clock_timestamp() returns timestamptz
            language sql volatile as 'select instant from public._test_clock where singleton' ''')
        # O SET search_path=public do trigger sobrepõe PGOPTIONS e deixa
        # pg_catalog implicitamente primeiro. Só no banco descartável, faça
        # a captura usar o mesmo relógio congelado das consultas e do Python.
        c.execute('''alter function public.psapp_inventory_context()
            set search_path=public,pg_catalog''')
        # Mesmo vazamento em qualquer função/trigger que use clock_timestamp() com
        # SET search_path=public: sem isto lê o relógio real e os testes de prazo (ex.: prazo
        # inicial de 7 dias do perfil) quebram quando a data real passa de TEST_NOW + 7 dias.
        for oid, in c.execute('''select p.oid::regprocedure::text from pg_proc p
                where p.pronamespace='public'::regnamespace and p.prosrc ilike '%clock_timestamp%'
                  and p.proconfig @> array['search_path=public']''').fetchall():
            c.execute(f'alter function {oid} set search_path=public,pg_catalog')
    with tx() as conn:
        seed.base(conn)
    yield
    close_pool()


BUSINESS_TABLES = ['operational_leases', 'session_events', 'session_input_tokens', 'session_connections', 'game_sessions', 'refunds', 'payment_events',
                   'payments', 'webhook_events', 'queue_entries', 'reservation_holds', 'coupon_redemptions', 'cancellation_requests',
                   'service_incidents', 'ps5_cloud_incidents', 'reservations', 'coupons', 'price_packages', 'blackout_windows', 'console_game_assignments',
                   'streaming_channels', 'console_operating_hours', 'console_connection_tests', 'console_health_samples',
                   'remote_play_pairings', 'console_method_changes', 'console_connection_configs', 'consoles', 'control_adapters',
                   'capture_devices', 'console_agents', 'game_genres', 'game_platforms', 'favorites', 'incident_solutions', 'games', 'notifications',
                   'notification_deliveries', 'dev_mailbox', 'support_attachments', 'support_messages', 'support_tickets', 'data_subject_requests',
                   'policy_acceptances', 'linked_accounts', 'oauth_states', 'mfa_recovery_codes', 'mfa_factors',
                   'password_reset_tokens', 'email_verification_codes', 'auth_sessions', 'role_assignments',
                   'notification_preferences', 'users', 'rate_limit_buckets', 'global_settings', 'physical_console_devices',
                   'ai_provider_config', 'turn_reports', 'turn_session_usage', 'turn_usage', 'access_records']


BUSINESS_TABLES += ['account_deletion_outbox', 'deletion_idempotency', 'deleted_email_blocks', 'deleted_email_key_versions']
BUSINESS_TABLES += ['spectator_revocations', 'spectator_grants', 'spectator_attempts']
BUSINESS_TABLES += ['streamer_application_events', 'streamer_applications']
BUSINESS_TABLES += ['streamer_partnership_notes', 'streamer_partnership_events', 'streamer_partnerships', 'streamer_fraud_holds']
BUSINESS_TABLES += ['streamer_commission_decisions', 'streamer_commissions', 'streamer_payouts', 'streamers']
BUSINESS_TABLES += ['stripe_debt_offsets', 'stripe_recoveries', 'stripe_divergences',
                    'stripe_batch_items', 'stripe_transfers', 'stripe_splits', 'stripe_batches', 'stripe_accounts']

_BACKGROUND_THREAD_NAMES = ('stripe-reconcile', 'psapp-inventory-renew')


class _SyncWorkerStripeGateway:
    """Card 679: delega ao modulo real, mas aguarda stripe-reconcile terminar dentro de worker.tick()."""

    def __init__(self, module):
        self._module = module

    def reconcile_in_background(self):
        thread = self._module.reconcile_in_background()
        if thread is not None:
            thread.join(timeout=10.0)
            if thread.is_alive():
                raise RuntimeError('Thread stripe-reconcile ainda ativa apos 10.0s')
        return thread

    def __getattr__(self, name):
        return getattr(self._module, name)


def _drain_background_threads(timeout: float = 10.0) -> None:
    """Card 679: aguarda threads daemon que acessam o banco antes do teardown/TRUNCATE."""
    deadline = time.monotonic() + timeout
    while True:
        alive = [t for t in threading.enumerate()
                 if t is not threading.current_thread() and t.is_alive()
                 and t.name.startswith(_BACKGROUND_THREAD_NAMES)]
        if not alive:
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            names = ', '.join(t.name for t in alive)
            raise RuntimeError(f'Thread(s) de fundo ainda ativa(s) apos {timeout:.1f}s: {names}')
        for thread in alive:
            thread.join(timeout=max(0.01, deadline - time.monotonic()))


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item):
    try:
        yield
    finally:
        _drain_background_threads()


@pytest.fixture(autouse=True)
def clean(database, monkeypatch):
    from app import worker
    from app.services import stripe_gateway

    monkeypatch.setattr(worker, 'stripe_gateway', _SyncWorkerStripeGateway(stripe_gateway))
    original_set_now = timeutil.set_now

    def set_now(value):
        instant = TEST_NOW if value is None else value
        with psycopg.connect(TEST_DB, autocommit=True) as c:
            c.execute('update public._test_clock set instant=%s where singleton', (instant,))
        original_set_now(instant)

    monkeypatch.setattr(timeutil, 'set_now', set_now)
    timeutil.set_now(TEST_NOW)
    _drain_background_threads()
    with get_pool().connection() as c:
        c.execute('alter table audit_logs disable trigger audit_logs_no_update')
        try:
            c.execute('truncate ' + ', '.join(BUSINESS_TABLES) + ', audit_logs restart identity cascade')
        finally:
            c.execute('alter table audit_logs enable trigger audit_logs_no_update')
    with tx() as conn:
        conn.execute("delete from policy_documents where kind='streamer_terms' and version='teste-660'")
        seed.base(conn)
        conn.execute('insert into payment_provider_config(id) values (1) on conflict do nothing')
    from app.gamebridge.registry import _ADAPTERS
    from app.services import scheduling
    scheduling.clear_availability_cache()
    sim = _ADAPTERS['simulated']
    sim._streams.clear(); sim._revoked.clear(); sim.inputs.clear(); sim.fail_health.clear(); sim.fail_prepare.clear()
    try:
        yield
    finally:
        _drain_background_threads()
        original_set_now(None)


@pytest.fixture
def freeze():
    def _f(dt: datetime):
        timeutil.set_now(dt)
        return dt
    return _f


class Api:
    """TestClient com envio automático do header CSRF (double-submit)."""

    def __init__(self):
        self.c = TestClient(app)

    def _h(self, headers=None):
        h = dict(headers or {})
        tok = self.c.cookies.get(CSRF_COOKIE)
        if tok:
            h['X-CSRF-Token'] = tok
        return h

    def get(self, url, **kw): return self.c.get(url, **kw)
    def post(self, url, json=None, headers=None, **kw): return self.c.post(url, json=json, headers=self._h(headers), **kw)
    def put(self, url, json=None, headers=None, **kw): return self.c.put(url, json=json, headers=self._h(headers), **kw)
    def patch(self, url, json=None, headers=None, **kw): return self.c.patch(url, json=json, headers=self._h(headers), **kw)
    def delete(self, url, headers=None, json=None, **kw):
        # Exclusões administrativas exigem motivo (DeleteIn); os testes usam um motivo padrão.
        body = {'reason': 'Remoção em teste automatizado'} if json is None else json
        return self.c.request('DELETE', url, headers=self._h(headers), json=body, **kw)


def make_user(username='jogador1', email=None, password='SenhaForte123', roles=('client',), verified=True,
              accept_terms=True) -> dict:
    username = username if len(username) >= 3 else username + '_jg'
    email = email or f'{username.lower()}@teste.com'
    with tx() as conn:
        u = insert(conn, 'users', {'full_name': f'Pessoa {username}', 'username': username, 'email': email,
                                   'password_hash': security.hash_password(password),
                                   'status': 'active' if verified else 'pending_verification',
                                   'adult_confirmed_at': timeutil.now(),
                                   'email_verified_at': timeutil.now() if verified else None})
        for r in roles:
            conn.execute('insert into role_assignments(user_id, role_id) select %s, id from roles where code=%s', (u['id'], r))
        conn.execute('insert into notification_preferences(user_id) values (%s)', (u['id'],))
        if accept_terms:   # card 655: como no cadastro real, a conta já aceitou os termos vigentes
            conn.execute('''insert into policy_acceptances(user_id, policy_id, context)
                select %s, id, 'signup' from policy_documents where kind in ('terms','privacy') and is_current''', (u['id'],))
    return {**u, 'password': password}


def accept_payload(api, **overrides) -> dict:
    """Corpo de /me/accept-terms com os documentos que a tela mostraria agora."""
    documents = {kind: api.get(f'/policies/{kind}').json()['text_hash'] for kind in ('terms', 'privacy', 'cancellation')}
    return {'accept_terms': True, 'accept_privacy': True, 'confirm_adult': True, 'documents': documents, **overrides}


def enrollment_payload(policy, password='SenhaForte123'):
    """Contrato completo do endpoint legado, agora com a mesma confirmação da adesão."""
    return {'policy_version_id': policy['id'], 'accepted': True, 'password': password,
            'accepted_sections': list(range(len(policy['sections']))), 'text_hash': policy['text_hash']}


def login(user: dict) -> Api:
    api = Api()
    r = api.post('/auth/login', json={'email': user['email'], 'password': user['password']})
    assert r.status_code == 200, r.text
    return api


def add_pix(conn, user_id, kind='pix') -> None:
    """Destino de repasse fictício (publicar console de proprietário exige chave Pix)."""
    from app.core import security

    conn.execute('''insert into owner_payout_destinations(user_id, kind, destination_enc, masked)
                    values (%s,%s,%s,'••••99') on conflict (user_id) do update set kind=excluded.kind,
                    destination_enc=excluded.destination_enc''',
                 (user_id, kind, security.encrypt('{"pix_key":"teste@example.com"}')))


def admin_api(username='chefe', role='superadmin') -> tuple[Api, dict]:
    u = make_user(username, roles=('client', role))
    api = login(u)
    secret = api.post('/me/mfa/setup').json()['secret']
    code = pyotp.TOTP(secret).at(timeutil.now())
    r = api.post('/me/mfa/confirm', json={'code': code})
    assert r.status_code == 200, r.text
    return api, u


@pytest.fixture
def world(freeze):
    """Cenário padrão: PS5 nº 01 simulado/validado/publicado com GTA VI em 02/12/2026 08:00–10:00 (Fortaleza),
    pacotes 10/30 min, setup configurável (padrão 0 nos testes de borda)."""
    freeze(at(2, 7, 0))
    n = timeutil.now()
    with tx() as conn:
        conn.execute("insert into global_settings(key, value) values ('setup_minutes', '0')")
        conn.execute("insert into global_settings(key, value) values ('join_bonus_seconds', '0')")   # testes de borda exatos
        ag = insert(conn, 'console_agents', {'name': 'sim-1', 'host_name': 'sim', 'is_simulated': True, 'status': 'online'})
        plat = one(conn, "select id from platforms where code='PS5'")
        c = insert(conn, 'consoles', {'code': 'PS5-01', 'name': 'PS5 nº 01', 'platform_id': plat['id'], 'status': 'online', 'agent_id': ag['id']})
        insert(conn, 'console_connection_configs', {'console_id': c['id'], 'method': 'simulated', 'agent_id': ag['id'], 'connection_status': 'online',
                                                    'video_validated_at': n, 'audio_validated_at': n, 'control_validated_at': n,
                                                    'heartbeat_validated_at': n, 'validated_at': n})
        conn.execute('update consoles set is_published=true where id=%s', (c['id'],))
        g = insert(conn, 'games', {'slug': 'gta-vi', 'title': 'GTA VI', 'status': 'published', 'is_demo': True, 'min_minutes': 10, 'max_minutes': 120})
        insert(conn, 'game_platforms', {'game_id': g['id'], 'platform_id': plat['id']})
        a = insert(conn, 'console_game_assignments', {'console_id': c['id'], 'game_id': g['id'], 'starts_at': at(2, 8), 'ends_at': at(2, 10)})
        insert(conn, 'price_packages', {'name': '10 min', 'minutes': 10, 'price_cents': 3000})
        insert(conn, 'price_packages', {'name': '30 min', 'minutes': 30, 'price_cents': 5000})
    return {'console': c, 'game': g, 'assignment': a, 'agent': ag, 'platform': plat}


def reserve(api: Api, world, minutes, mode='queue', start_at=None, **extra):
    body = {'game_id': str(world['game']['id']), 'minutes': minutes, 'mode': mode, 'accept_policy': True, **extra}
    if start_at is not None:
        body['start_at'] = start_at.isoformat()
    return api.post('/reservations', json=body)


def pay(api: Api, reservation_id, outcome='approved'):
    r = api.post(f'/reservations/{reservation_id}/checkout', json={'method': 'pix'})
    assert r.status_code == 200, r.text
    return api.post(f"/payments/simulated/{r.json()['payment_id']}/notify", json={'outcome': outcome})


def last_email(to: str) -> dict | None:
    with get_pool().connection() as c:
        return c.execute('select * from dev_mailbox where to_address=%s order by id desc limit 1', (to,)).fetchone()


def link_streamers() -> None:
    """Card 597 S1: o recebedor é só `streamers.user_id`. Vincula os cadastros ainda soltos com o mesmo SQL do
    preenchimento da migração 142 (conta de proprietário ou e-mail confirmado), já com os termos aceitos."""
    sql = (Path(__file__).resolve().parents[1] / 'migrations/142_streamer_vinculo_termos.sql').read_text(encoding='utf-8')
    with tx() as conn:
        conn.execute(sql.split('-- BACKFILL-INICIO')[1].split('-- BACKFILL-FIM')[0])
        conn.execute('''insert into policy_acceptances(user_id, policy_id, context)
            select distinct s.user_id, d.id, 'streamer_enrollment' from streamers s
            join policy_documents d on d.kind='streamer_terms' and d.is_current where s.user_id is not null
            on conflict do nothing''')
