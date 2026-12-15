from unittest.mock import Mock

import pytest

from consoleagent.inventory import query_inventory


def response(titles):
    return {'clients': [{'duid': 'device', 'platform': 'PS5',
                         'systemData': {'installedTitles': {'titles': titles}}}]}


@pytest.mark.parametrize('status,body,result,codes', [
    (200, response([]), 'success', []),
    (503, {}, 'unavailable', []),
    (429, {}, 'unavailable', []),
    (200, {}, 'invalid', []),
    (200, response([{}]), 'invalid', []),
    (200, response([{'npTitleId': 123}]), 'invalid', []),
    (200, response([{'npTitleId': 'ppsa12345_00'}, {'npTitleId': 'PPSA12345'}]),
     'success', ['PPSA12345']),
])
def test_inventory_outcomes(status, body, result, codes):
    client = Mock()
    client.cloud.return_value = status, body
    assert query_inventory(client, 'device') == {'result': result, 'codes': codes,
        **({'reason': 'sony_unavailable'} if result == 'unavailable' else {})}


def test_pagination_and_wrong_or_duplicate_target():
    client = Mock()
    client.cloud.side_effect = [(200, {'clients': [{'duid': str(i)} for i in range(10)]}),
                               (200, response([]))]
    assert query_inventory(client, 'device')['result'] == 'success'
    assert client.cloud.call_args.kwargs['params']['offset'] == 10
    client.cloud.side_effect = None
    for rows in ([], response([])['clients'] * 2):
        client.cloud.return_value = 200, {'clients': rows}
        assert query_inventory(client, 'device')['result'] == 'invalid'


def test_network_failure_is_sanitized():
    client = Mock()
    client.cloud.side_effect = RuntimeError('secret')
    assert query_inventory(client, 'device') == {
        'result': 'unavailable', 'codes': [], 'reason': 'sony_unavailable'}


@pytest.mark.parametrize('failure,reason', [
    ('link_expired', 'link_expired'), ('refresh_unavailable', 'sony_unavailable'),
    ('cooldown', 'cooldown'), ('token=SECRET', 'sony_unavailable')])
def test_card327_cloud_failure_reports_only_safe_reason(failure, reason, caplog):
    from consoleagent.presence_app import _Failure
    client = Mock()
    client.cloud.side_effect = _Failure(failure)
    assert query_inventory(client, 'device')['reason'] == reason
    assert 'SECRET' not in caplog.text


def test_launcher_keeps_empty_fallback_and_existing_regional_codes(tmp_path):
    from consoleagent.cloud_launch import CloudLauncher
    client = Mock()
    launcher = CloudLauncher(client, 'device', journal_dir=tmp_path)
    client.cloud.return_value = 200, response([])
    assert launcher._inventory() is None
    client.cloud.return_value = 200, response([{'npTitleId': 'PCJS12345_00'}])
    assert launcher._inventory() == {'PCJS12345'}
