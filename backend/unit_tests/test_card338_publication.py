"""#338: SQL PostgreSQL real em tabelas temporárias; nenhuma Sony ou produção."""
import base64
import os
import random

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
import pytest

from app.core.errors import AppError
from app.services import game_offerings as service
from app.services.profile_policy import normalize_account


@pytest.fixture
def db():
    dsn = os.getenv('TEST_DATABASE_URL') or os.getenv('BUG261_TEST_DATABASE_URL')
    if not dsn:
        pytest.skip('Defina DSN explícita de PostgreSQL local descartável para #338')
    info = conninfo_to_dict(dsn)
    assert info.get('host', '') in ('', 'localhost', '127.0.0.1', '::1')
    assert 'test' in info.get('dbname', '').lower()
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        conn.execute("""
            create temp table global_settings (key text, value jsonb);
            create temp table platforms (id text, code text);
            create temp table consoles (id text, platform_id text, owner_user_id text,
                physical_device_id text, owner_ps5_selection_id text, is_published bool);
            create temp table console_connection_configs (console_id text, method text,
                network_route text, ps5_selection_id text);
            create temp table ps5_console_selections (id text, psn_account_id text,
                invalidated_at timestamptz, console_id text, physical_device_id text,
                owner_user_id text, revision int);
            create temp table psn_accounts (id text, account_id text, status text, agent_action text);
            create temp table psapp_links (psn_account_id text, confirmed_account_id text,
                state text, cleanup_pending bool, revision int);
            create temp table game_launch_scripts (console_id text, game_id text, title_id text,
                detection_approved_at timestamptz, detection_submitted_at timestamptz,
                detected_at timestamptz);
            create temp table psapp_inventory_snapshots (id text, console_id text, psn_account_id text,
                selection_id text, selection_revision int, link_revision int,
                result text, captured_at timestamptz, codes text[]);
            create temp table games (id text, title text, status text, deleted_at timestamptz);
            create temp table console_game_assignments (console_id text, game_id text,
                status text, ends_at timestamptz);
            insert into global_settings values ('psapp_link_enabled', 'true');
            insert into platforms values ('p', 'PS5');
            insert into consoles values ('c', 'p', null, 'physical', null, false);
            insert into console_connection_configs values ('c','remote_play_native','internet_psn','s');
            insert into ps5_console_selections values ('s','a',null,'c','physical',null,1);
            insert into psn_accounts values ('a','12345','linked',null);
            insert into psapp_links values ('a','12345','active',false,1);
            insert into game_launch_scripts values ('c','g','PPSA12345',now(),null,now());
            insert into psapp_inventory_snapshots values
                ('snap','c','a','s',1,1,'success',clock_timestamp(),array['PPSA12345']);
            insert into games values ('g','Jogo sintético','published',null);
            insert into console_game_assignments values ('c','g','active',now()+interval '10 years');
        """)
        yield conn
        conn.rollback()


def encoded(number):
    return base64.b64encode(number.to_bytes(8, 'little')).decode()


def test_detection_indicator_requires_observation_in_postgres(db):
    assert service.publication_games(db, 'c', explain=False)['detection'] == {
        'total_count': 1, 'recognized_count': 1,
    }
    db.execute('update game_launch_scripts set detected_at=null')
    assert service.publication_games(db, 'c', explain=False)['detection'] == {
        'total_count': 1, 'recognized_count': 0,
    }


@pytest.mark.parametrize('owner', [False, True])
@pytest.mark.parametrize('account,confirmed,ready,reason', [
    (encoded(3123456789012345678), '3123456789012345678', True, None),
    ('3123456789012345678', encoded(3123456789012345678), True, None),
    ('00012345', encoded(12345), True, None),
    (encoded(2**64-1), str(2**64-1), True, None),
    (encoded(12345), '12346', False, 'conta PSN diferente da do PlayStation App'),
    ('invalid', '12345', False, 'identidade da conta PSN inválida'),
    ('12345', 'invalid', False, 'identidade da conta PSN inválida'),
    ('0', '0', False, 'identidade da conta PSN inválida'),
    ('18446744073709551616', '18446744073709551616', False, 'identidade da conta PSN inválida'),
    (encoded(12345)[:-2] + 'B=', '12345', False, 'identidade da conta PSN inválida'),
])
def test_publication_and_inventory_use_same_identity(db, owner, account, confirmed, ready, reason):
    db.execute('update psn_accounts set account_id=%s', (account,))
    db.execute('update psapp_links set confirmed_account_id=%s', (confirmed,))
    if owner:
        db.execute("update consoles set owner_user_id='owner', owner_ps5_selection_id='s'")
        db.execute("update ps5_console_selections set owner_user_id='owner'")
        # A seleção do proprietário tem precedência sobre a configuração do admin.
        db.execute("update console_connection_configs set ps5_selection_id=null")
    row = db.execute(f"select {service.psn_ready_sql('c.id')} ready, "
        f"{service.inventory_sql('c.id', 'g.id')} inventory from consoles c cross join games g").fetchone()
    assert row == {'ready': ready, 'inventory': ready}
    assert bool(service.publication_games(db, 'c', owner=owner, explain=False)['offered_count']) == ready
    if ready:
        service.require_publishable(db, 'c', owner=owner)
    else:
        with pytest.raises(AppError) as error:
            service.require_publishable(db, 'c', owner=owner)
        assert reason in error.value.message
        assert 'Conexão e transmissão' in error.value.message


@pytest.mark.parametrize('mutation', [
    'delete from psapp_links',
    "update psapp_links set state='revoked'",
    'update psapp_links set cleanup_pending=true',
    'delete from ps5_console_selections',
])
@pytest.mark.parametrize('owner', [False, True])
def test_missing_link_has_distinct_resolution(db, mutation, owner):
    db.execute(mutation)
    message = service.publication_blocker(db, 'c', owner=owner)
    assert 'vínculo do PlayStation App ausente ou cancelado' in message
    assert 'Conexão e transmissão' in message
    assert 'conta PSN diferente' not in message


def test_sql_normalizer_matches_python_including_boundaries(db):
    rng = random.Random(338)
    values = [None, '', '0', '00000', '-1', '+1', ' 1', '1\n', '1.0',
        '18446744073709551616', '000000000000000000001', '!!!!!!!!!!!=',
        'AAAAAAAAAAA=', 'AAAAAAAAAAB=', 'AQAAAAAAAA==', 'AQAAAAAAAAA=\n']
    for number in [1, 255, 256, 2**63, 2**64-1] + [rng.randrange(1, 2**64) for _ in range(40)]:
        values.extend([str(number), encoded(number)])
    for value in values:
        try:
            expected = int(normalize_account(value))
        except AppError:
            expected = None
        actual = db.execute(f'select {service.account_identity_sql("v")} identity from (values (%s::text)) t(v)',
                            (value,)).fetchone()['identity']
        assert actual == expected, repr(value)
