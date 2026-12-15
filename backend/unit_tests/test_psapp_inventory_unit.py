"""Serviço real carregado sem infraestrutura PostgreSQL; I/O substituído em memória."""
import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest


def service():
    import re
    import runpy
    ns = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'app/core/errors.py'))
    tree = ast.parse((Path(__file__).resolve().parents[1] / 'app/services/psapp_inventory.py').read_text(encoding='utf-8'))
    tree.body = [n for n in tree.body if isinstance(n, ast.FunctionDef)]
    import logging
    ns.update(re=re, timedelta=timedelta, TTL=300, COOLDOWN=30, log=logging.getLogger('psapp_inventory_test'))
    exec(compile(tree, 'psapp_inventory.py', 'exec'), ns)
    return ns


def test_transport_result_is_strict_and_sanitized():
    s = service()
    for value in (None, {}, {'result': 'success', 'codes': ['secret']},
                  {'result': 'unavailable', 'codes': ['PPSA12345']},
                  {'result': 'success', 'codes': 'PPSA12345'}):
        assert s['validate_result'](value) == {'result': 'invalid', 'codes': []}
    assert s['validate_result']({'result': 'success', 'codes': []})['result'] == 'success'
    assert s['validate_result']({'result': 'success', 'codes': ['pcjs12345_00']}) == {
        'result': 'success', 'codes': ['PCJS12345']}
    assert s['match_catalog'](['PCJS12345'], []) == ([], [{'code': 'PCJS12345', 'reason': 'unknown'}])


def test_mapping_exact_unknown_ambiguous_and_region_edition():
    s = service()
    rows = [{'id': 'one', 'title': 'One', 'title_id': 'ppsa12345_00'},
            {'id': 'one', 'title': 'One', 'title_id': 'PPSA12345'},
            {'id': 'two', 'title': 'Two', 'title_id': 'CUSA54321'},
            {'id': 'three', 'title': 'Other edition', 'title_id': 'CUSA54321'},
            {'id': 'four', 'title': 'Other region', 'title_id': 'PPSA12346'}]
    games, pending = s['match_catalog'](['PPSA12345', 'CUSA54321', 'PPSA99999'], rows)
    assert [g['id'] for g in games] == ['one']
    assert pending == [{'code': 'CUSA54321', 'reason': 'ambiguous'},
                       {'code': 'PPSA99999', 'reason': 'unknown'}]


@pytest.mark.parametrize('age,result,reusable', [(299, 'success', True), (300, 'success', False),
    (29, 'invalid', True), (30, 'invalid', False), (29, 'unavailable', True), (-1, 'success', False)])
def test_cache_validity_and_failure_backoff(age, result, reusable):
    s = service()
    now = datetime.now(timezone.utc)
    assert s['reusable']({'captured_at': now-timedelta(seconds=age), 'result': result}, now) == reusable


def test_revision_and_selection_changes_reject_external_result():
    s = service()
    before = dict(selection_id='s', selection_revision=1, link_revision=2, vault_ref='v', agent_id='a')
    for key in before:
        with pytest.raises(s['AppError']):
            s['same_context'](before, {**before, key: 'changed'})


def test_failed_or_expired_snapshot_cannot_save():
    s = service()
    s['get_settings'] = lambda c: {'psapp_link_enabled': True}
    s['_console_context'] = lambda *args, **kwargs: {'psn_account_id': 'a'}
    s['_context'] = lambda *args, **kwargs: {}
    s['_latest'] = lambda *args: {'result': 'unavailable', 'codes': [], 'fresh': True}
    s['_catalog'] = Mock(return_value=[])
    with pytest.raises(s['AppError']):
        s['require_game'](Mock(), 'console', 'game')
    s['_catalog'].assert_not_called()


def harness():
    from types import SimpleNamespace
    s = service()
    now = datetime.now(timezone.utc)
    context = dict(selection_id='s', selection_revision=1, link_revision=2, vault_ref='v',
                   agent_id='a', psn_account_id='a', console_id='c', device_identity_enc='cipher')
    s['_context'] = Mock(return_value=context)
    s['flow'] = SimpleNamespace(require_enabled=Mock(), _transport=Mock(return_value='target'),
                                _send=Mock(return_value={'result': 'success', 'codes': []}))
    s['security'] = SimpleNamespace(decrypt=lambda v: 'private-device')
    s['_latest'] = Mock(return_value=None)
    s['_view'] = lambda c, ctx, row: row
    s['audit_event'] = Mock()
    def one(conn, query, params=None):
        if 'pg_try_advisory' in query:
            return {'acquired': True}
        if 'instant' in query:
            return {'instant': now}
        if 'insert into psapp_inventory' in query:
            return {'id': 'snapshot', 'result': params[-2], 'codes': params[-1], 'captured_at': now}
        raise AssertionError(query)
    s['one'] = Mock(side_effect=one)
    return s, now


def test_capture_empty_failure_invalid_and_persistence():
    for payload, expected in [({'result': 'success', 'codes': []}, 'success'),
                              ({'result': 'unavailable', 'codes': []}, 'unavailable'),
                              ({}, 'invalid')]:
        s, _ = harness()
        s['flow']._send.return_value = payload
        assert s['_read'](Mock(), 'a', 'c')['result'] == expected
        assert any('insert into psapp_inventory' in c.args[1] for c in s['one'].call_args_list)


def test_valid_cache_avoids_network_and_refresh_enforces_cooldown():
    s, now = harness()
    snapshot = {'result': 'success', 'codes': [], 'captured_at': now}
    s['_latest'].return_value = snapshot
    assert s['_read'](Mock(), 'a', 'c') == snapshot
    s['flow']._send.assert_not_called()
    with pytest.raises(s['AppError']) as exc:
        s['_read'](Mock(), 'a', 'c', refresh=True)
    assert exc.value.code == 'psapp_inventory_cooldown'
    s['flow']._send.assert_not_called()


def test_revision_race_cannot_persist_and_busy_cannot_call_agent():
    s, _ = harness()
    old = s['_context'].return_value
    s['_context'].side_effect = [old, {**old, 'selection_revision': 99}]
    with pytest.raises(s['AppError']):
        s['_read'](Mock(), 'a', 'c')
    assert not any('insert into psapp_inventory' in c.args[1] for c in s['one'].call_args_list)
    s, _ = harness()
    s['one'].side_effect = lambda *args: {'acquired': False}
    with pytest.raises(s['AppError']) as exc:
        s['_read'](Mock(), 'a', 'c')
    assert exc.value.code == 'psapp_inventory_busy'
    s['flow']._send.assert_not_called()


def test_offline_transport_is_persisted_as_unavailable():
    s, _ = harness()
    s['flow']._transport.side_effect = RuntimeError('secret')
    assert s['_read'](Mock(), 'a', 'c')['result'] == 'unavailable'


def test_card327_failure_reason_is_allowlisted_and_survives_validation():
    s = service()
    for reason in ('sony_unavailable', 'link_expired', 'agent_unavailable', 'cooldown', 'link_changed'):
        result = s['validate_result']({'result': 'unavailable', 'codes': [], 'reason': reason})
        assert result['reason'] == reason
    assert 'reason' not in s['validate_result']({
        'result': 'unavailable', 'codes': [], 'reason': 'token=SECRET'})


def assignment_harness(rows, codes):
    s = service()
    s['get_settings'] = lambda c: {'psapp_link_enabled': True}
    s['_console_context'] = lambda *a: {'psn_account_id': 'account', 'network_route': 'internet_psn'}
    s['_context'] = lambda *a, **kw: {}
    s['_latest'] = lambda *a: {'result': 'success', 'fresh': True, 'codes': codes}
    s['_catalog'] = lambda *a: rows
    s['one'] = lambda *a: None
    return s


def test_card328_game_without_code_cannot_be_linked_even_as_pending():
    # Antes do #328 qualquer jogo era vinculável com inventário não vazio (GTA VI sem estar instalado).
    s = assignment_harness([], ['PPSA12345'])
    for pending in (True, False):
        with pytest.raises(s['AppError']) as exc:
            s['require_game'](Mock(), 'console', 'game', allow_pending=pending)
        assert exc.value.code == 'psapp_game_unmapped'
    s = assignment_harness([{'id': 'other', 'title': 'Other', 'title_id': 'PPSA99999'}], ['PPSA12345'])
    with pytest.raises(s['AppError']) as exc:
        s['require_game'](Mock(), 'console', 'game', allow_pending=True)
    assert exc.value.code == 'psapp_game_unmapped'


def test_card328_stale_inventory_only_for_paid_preparation():
    s = assignment_harness([{'id': 'game', 'title': 'Game', 'title_id': 'PPSA12345', 'status': 'published'}], ['PPSA12345'])
    s['_latest'] = lambda *a: {'result': 'unavailable', 'fresh': True, 'codes': []}
    s['_latest_success'] = lambda *a: {'result': 'success', 'fresh': False, 'codes': ['PPSA12345']}
    s['one'] = lambda *a: {'approved': True}
    s['require_game'](Mock(), 'console', 'game', allow_stale=True)
    with pytest.raises(s['AppError']) as exc:   # Sony falhou: mensagem própria, não "expirou"
        s['require_game'](Mock(), 'console', 'game')
    assert exc.value.code == 'psapp_inventory_unavailable'
    s['_latest_success'] = lambda *a: None   # sem sucesso dentro do teto de idade
    with pytest.raises(s['AppError']) as exc:
        s['require_game'](Mock(), 'console', 'game', allow_stale=True)
    assert exc.value.code == 'psapp_inventory_unavailable'
    s['_latest'] = lambda *a: None
    with pytest.raises(s['AppError']) as exc:
        s['require_game'](Mock(), 'console', 'game', allow_stale=True)
    assert exc.value.code == 'psapp_inventory_expired'


def test_card328_failure_kind_has_class_and_status_but_no_message():
    s = service()
    class Boom(Exception):
        status_code = 503
    assert s['failure_kind'](Boom('token=secret duid=abc')) == 'Boom:503'
    assert s['failure_kind'](RuntimeError('secret')) == 'RuntimeError'
    class Failed(Exception):
        status = 502   # AppError expõe .status
    assert s['failure_kind'](Failed('token=secret')) == 'Failed:502'


def test_card328_draft_games_are_linkable_and_flag_detection():
    s = service()
    rows = [{'id': 'd', 'title': 'FIFA 27', 'title_id': 'PPSA11111', 'status': 'draft', 'detected': False},
            {'id': 'a', 'title': 'Archived', 'title_id': 'PPSA22222', 'status': 'archived'}]
    games, pending = s['match_catalog'](['PPSA11111', 'PPSA22222'], rows)
    assert games == [{'id': 'd', 'title': 'FIFA 27', 'status': 'draft', 'detected': False}]
    assert pending == [{'code': 'PPSA22222', 'reason': 'unpublished'}]


def test_known_game_absent_from_inventory_cannot_be_linked_even_as_pending():
    s = assignment_harness([{'id': 'game', 'title': 'Game', 'title_id': 'PPSA12345'}], [])
    with pytest.raises(s['AppError']) as exc:
        s['require_game'](Mock(), 'console', 'game', allow_pending=True)
    assert exc.value.code == 'psapp_game_not_installed'


def test_installed_mapping_still_needs_local_detection_to_play():
    s = assignment_harness([{'id': 'game', 'title': 'Game', 'title_id': 'PPSA12345'}], ['PPSA12345'])
    s['require_game'](Mock(), 'console', 'game', allow_pending=True)
    with pytest.raises(s['AppError']) as exc:
        s['require_game'](Mock(), 'console', 'game')
    assert exc.value.code == 'psapp_detection_pending'
    s['one'] = lambda *a: {'approved': True}
    s['require_game'](Mock(), 'console', 'game')


def test_pending_assignment_does_not_relax_lan_or_ps4():
    s = assignment_harness([], ['PPSA12345'])
    s['_console_context'] = lambda *a: {'psn_account_id': 'account', 'network_route': 'lan'}
    with pytest.raises(s['AppError']) as exc:
        s['require_game'](Mock(), 'console', 'game', allow_pending=True)
    assert exc.value.code == 'psapp_game_unmapped'
    s['_console_context'] = lambda *a: None
    s['_latest'] = Mock(side_effect=AssertionError('PS4 não consulta inventário'))
    s['require_game'](Mock(), 'console', 'game', allow_pending=True)


def test_card328_draft_game_cannot_be_released_to_player_but_can_be_linked():
    s = assignment_harness([{'id': 'game', 'title': 'Game', 'title_id': 'PPSA12345', 'status': 'draft'}], ['PPSA12345'])
    s['require_game'](Mock(), 'console', 'game', allow_pending=True)
    s['one'] = lambda *a: {'approved': True}
    with pytest.raises(s['AppError']) as exc:
        s['require_game'](Mock(), 'console', 'game', for_play=True)
    assert exc.value.code == 'psapp_game_unpublished'


def test_card332_unknown_code_gets_only_the_name_detected_on_a_console():
    """Nome só de reconhecimento feito no console ativo e aprovado; cadastro digitado ou sem aprovação não vale."""
    import sqlite3
    db = sqlite3.connect(':memory:')
    db.row_factory = lambda c, row: dict(zip([x[0] for x in c.description], row))
    db.executescript('''create table consoles (id text, deleted_at text);
        insert into consoles values ('c-active', null);
        create table game_launch_scripts (console_id text, title_id text, title_name text,
        detected_by text, updated_at text, detection_approved_at text);
        insert into game_launch_scripts values ('c-active','PPSA11111','Nome antigo','u','2026-01-01','ok'),
            ('c-active','PPSA11111','Nome do console','u','2026-02-01','ok'), ('c-active','PPSA22222','Digitado',null,'2026-02-01','ok'),
            ('c-active','PPSA33333','','u','2026-02-01','ok'), ('c-active','PPSA44444','Texto sem aprovação','u','2026-02-01',null),
            ('c-active','PPSA11111','Sobreposição sem aprovação','u','2026-03-01',null);''')

    class Conn:
        def execute(self, sql, params):
            import json
            sql = sql.replace('= any(%s)', ' in (select value from json_each(?))')
            return db.execute(sql, [json.dumps(p) for p in params])

    path = Path(__file__).resolve().parents[1] / 'app' / 'services' / 'psapp_inventory.py'
    node = next(n for n in ast.parse(path.read_text(encoding='utf-8')).body
                if isinstance(n, ast.FunctionDef) and n.name == 'name_unknown')
    ns = {'all_': lambda conn, sql, params=(): conn.execute(sql, params).fetchall()}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), ns)
    pending = [{'code': code, 'reason': 'unknown'} for code in ('PPSA11111', 'PPSA22222', 'PPSA33333', 'PPSA44444')]
    pending.append({'code': 'PPSA55555', 'reason': 'ambiguous'})
    result = ns['name_unknown'](Conn(), pending)
    assert result[0] == {'code': 'PPSA11111', 'reason': 'unknown', 'name': 'Nome do console'}
    assert all('name' not in item for item in result[1:])


def test_card346_catalog_and_name_unknown_ignore_deleted_consoles():
    """Card #346: _catalog() e name_unknown() ignoram roteiros de consoles excluídos (src.deleted_at is null)."""
    import sqlite3
    db = sqlite3.connect(':memory:')
    db.row_factory = lambda c, row: dict(zip([x[0] for x in c.description], row))
    db.executescript('''create table consoles (id text, deleted_at text);
        insert into consoles values ('c-deleted', '2026-12-10T00:00:00Z'), ('c-active', null);
        create table game_launch_scripts (console_id text, title_id text, title_name text,
            detected_by text, updated_at text, detection_approved_at text);
        insert into game_launch_scripts values
            ('c-deleted', 'PPSA11111', 'Gran Turismo 7 (excluido)', 'u', '2026-12-09', 'ok'),
            ('c-active', 'PPSA22222', 'Astro Bot (ativo)', 'u', '2026-12-11', 'ok');''')

    class Conn:
        def execute(self, sql, params):
            import json
            sql = sql.replace('= any(%s)', ' in (select value from json_each(?))')
            return db.execute(sql, [json.dumps(p) for p in params])

    path = Path(__file__).resolve().parents[1] / 'app' / 'services' / 'psapp_inventory.py'
    tree = ast.parse(path.read_text(encoding='utf-8'))
    name_node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'name_unknown')
    catalog_node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_catalog')
    ns = {'all_': lambda conn, sql, params=(): conn.execute(sql, params).fetchall()}
    exec(compile(ast.Module(body=[name_node], type_ignores=[]), str(path), 'exec'), ns)
    pending = [{'code': 'PPSA11111', 'reason': 'unknown'}, {'code': 'PPSA22222', 'reason': 'unknown'}]
    result = ns['name_unknown'](Conn(), pending)
    assert result == [
        {'code': 'PPSA11111', 'reason': 'unknown'},
        {'code': 'PPSA22222', 'reason': 'unknown', 'name': 'Astro Bot (ativo)'},
    ]
    # _catalog também filtra src.deleted_at is null no SQL.
    captured_sql = {}
    cat_ns = {'all_': lambda conn, sql, params=(): captured_sql.update(sql=sql) or []}
    exec(compile(ast.Module(body=[catalog_node], type_ignores=[]), str(path), 'exec'), cat_ns)
    cat_ns['_catalog'](None, 'c-new')
    assert 'join consoles src on src.id=s.console_id and src.deleted_at is null' in captured_sql['sql'].lower()
