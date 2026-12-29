"""Regressão da republicação automática; SQL real em SQLite isolado."""
import ast
import sys
from datetime import timedelta
from types import ModuleType, SimpleNamespace

import pytest

from test_recognized_offerings import Database, NOW, ROOT, functions


class ProfileDatabase(Database):
    def execute(self, sql, params=()):
        # SQLite exige AS para o alias do alvo de UPDATE; PostgreSQL aceita ambos.
        sql = sql.replace('update consoles c set', 'update consoles as c set').replace('::uuid[]', '')
        return super().execute(sql, params)


@pytest.mark.parametrize('owner', [None, 'owner'])
@pytest.mark.parametrize('download,upload,tested', [
    (None, None, None), (100, 50, None),
    (49.9, 15, NOW), (50, 14.9, NOW), (50, 15, NOW),
    (50, 15, NOW - timedelta(days=30)), (50, 15, NOW - timedelta(days=31)),
])
def test_profile_rollback_checks_owner_internet(monkeypatch, owner, download, upload, tested):
    db = ProfileDatabase()
    db.db.executescript('''
        create table physical_console_devices (id text, revision int, profile_requirement_enabled bool,
            profile_first_enabled_at text, profile_required_since text, profile_deadline text, profile_expired_at text);
        insert into physical_console_devices values ('device',0,true,null,null,null,null);
        create table console_profiles (physical_device_id text, verified_at text);
        alter table consoles add column physical_device_id text;
        alter table consoles add column profile_unpublished_revision int;
        alter table consoles add column publication_revision int;
        update consoles set physical_device_id='device', profile_unpublished_revision=1,
            publication_revision=1, is_published=false;
        alter table console_connection_configs add column video_validated_at text default 'ok';
        alter table console_connection_configs add column audio_validated_at text default 'ok';
        alter table console_connection_configs add column control_validated_at text default 'ok';
        alter table console_connection_configs add column heartbeat_validated_at text default 'ok';
        insert into owner_console_rates values ('c',false);
        create table owner_payout_destinations (user_id text, kind text);
        insert into owner_payout_destinations values ('owner','pix');
    ''')
    db.execute('''update consoles set owner_user_id=%s, network_download_mbps=%s,
                  network_upload_mbps=%s, network_tested_at=%s''', (owner, download, upload, tested))
    policy = ModuleType('app.routers.owner')
    for node in ast.parse((ROOT / 'routers/owner.py').read_text(encoding='utf-8')).body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id.startswith(('NETWORK_MIN_', 'OWNER_NETWORK_TEST_')):
                    setattr(policy, target.id, ast.literal_eval(node.value))
    monkeypatch.setitem(sys.modules, 'app.routers.owner', policy)
    ns = dict(__package__='app.services', timeutil=SimpleNamespace(now=lambda: NOW),
              device_for_console=lambda *a: {'id': 'device'}, timedelta=timedelta,
              one=lambda conn, sql, params: conn.execute(sql, params).fetchone(),
              current=lambda conn, cid: conn.execute('select * from consoles where id=%s', (cid,)).fetchone(),
              audit_event=lambda *a: None)
    functions('services/console_profiles.py', ['deactivate_requirement'], ns)
    result = ns['deactivate_requirement'](db, 'c')
    expected = owner is None or (tested is not None and tested >= NOW - timedelta(days=30)
                                 and download >= 50 and upload >= 15)
    assert bool(result['is_published']) is expected
    assert not db.execute('select profile_requirement_enabled from physical_console_devices').fetchone()['profile_requirement_enabled']
