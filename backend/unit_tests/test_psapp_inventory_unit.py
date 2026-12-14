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
    ns.update(re=re, timedelta=timedelta, TTL=300, COOLDOWN=30)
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
            return {'result': params[-2], 'codes': params[-1], 'captured_at': now}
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


def assignment_harness(rows, codes):
    s = service()
    s['get_settings'] = lambda c: {'psapp_link_enabled': True}
    s['_console_context'] = lambda *a: {'psn_account_id': 'account', 'network_route': 'internet_psn'}
    s['_context'] = lambda *a, **kw: {}
    s['_latest'] = lambda *a: {'result': 'success', 'fresh': True, 'codes': codes}
    s['_catalog'] = lambda *a: rows
    s['one'] = lambda *a: None
    return s


def test_first_assignment_can_wait_for_detection_but_cannot_play():
    s = assignment_harness([], ['PPSA12345'])
    s['require_game'](Mock(), 'console', 'game', allow_pending=True)
    with pytest.raises(s['AppError']) as exc:
        s['require_game'](Mock(), 'console', 'game')
    assert exc.value.code == 'psapp_game_unmapped'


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
