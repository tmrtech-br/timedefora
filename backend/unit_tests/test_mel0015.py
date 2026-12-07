"""Regressões do consentimento, sem necessidade de banco."""
import pytest
from app.core.errors import AppError
from app.services import legal
from app.services.settings_store import DEFAULTS


def setup_policy(monkeypatch, enabled=True):
    st = {**DEFAULTS, 'checkout_connection_consent_enabled': enabled, 'min_download_mbps': 80}
    monkeypatch.setattr(legal, 'get_settings', lambda conn: st)
    monkeypatch.setattr(legal, 'one', lambda *a: {
        'id': 'policy', 'version': 'MEL-0015-v1-minuta', 'title': 'Conexão',
        'body': 'Download {min_download_mbps}',
    })
    saved = []
    monkeypatch.setattr(legal, 'insert', lambda conn, table, data: saved.append(data))
    return st, saved


def test_disabled_does_not_read_or_write_policy(monkeypatch):
    assert DEFAULTS['checkout_connection_consent_enabled'] is False
    _, saved = setup_policy(monkeypatch, False)
    monkeypatch.setattr(legal, 'one', lambda *a: pytest.fail('consulta desnecessária'))
    assert legal.checkout_connection_policy(None) is None
    legal.accept_checkout_connection(None, {'id': 'r', 'user_id': 'u'}, None)
    assert not saved


def test_enabled_requires_exact_version_and_explicit_acceptance(monkeypatch):
    setup_policy(monkeypatch)
    for acceptance in (None, {}, {'accepted': False}, {'accepted': True, 'version': 'antiga'}):
        with pytest.raises(AppError):
            legal.accept_checkout_connection(None, {'id': 'r', 'user_id': 'u'}, acceptance)


def test_explicit_current_result_overrides_previous_test(monkeypatch):
    _, saved = setup_policy(monkeypatch)
    policy = legal.checkout_connection_policy(None)
    legal.accept_checkout_connection(None, {'id': 'r', 'user_id': 'u', 'client_network_test': {'status': 'poor'}},
                                     {'accepted': True, 'version': policy['version'], 'connection_test': None})
    assert saved[0]['connection_evidence'].obj['result'] == 'nao_feito'


@pytest.mark.parametrize('network, expected', [
    (None, 'nao_feito'), ({'status': 'poor'}, 'alto'),
    ({'status': 'inconclusive'}, 'inconclusivo'),
    ({'status': 'good', 'download_mbps': 90, 'rtt_ms': 10, 'jitter_ms': 5}, 'ok'),
    ({'status': 'good', 'download_mbps': 90, 'rtt_ms': 101, 'jitter_ms': 5}, 'alto'),
    ({'status': 'good', 'download_mbps': 90, 'rtt_ms': None, 'jitter_ms': 5}, 'inconclusivo'),
])
def test_acceptance_snapshots_network(monkeypatch, network, expected):
    st, saved = setup_policy(monkeypatch)
    policy = legal.checkout_connection_policy(None)
    assert policy['body'] == 'Download 80'
    r = {'id': 'r', 'user_id': 'u', 'client_network_test': network}
    legal.accept_checkout_connection(None, r, {'accepted': True, 'version': policy['version']})
    assert len(saved) == 1
    row = saved[0]
    assert row['accepted_at'].tzinfo is not None
    assert row['policy_id'] == 'policy'
    evidence = row['connection_evidence'].obj
    assert evidence['result'] == expected
    assert evidence['version'] == policy['version']
    assert 'ip' not in row and 'reason' not in evidence
    st['min_download_mbps'] = 81
    with pytest.raises(AppError):
        legal.accept_checkout_connection(None, r, {'accepted': True, 'version': policy['version']})
