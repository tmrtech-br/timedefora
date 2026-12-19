import logging
from types import SimpleNamespace
from consoleagent.ice_diagnostics import IceDiagnostic, safe_browser, candidates

def test_privacy_and_multiple_sessions(caplog):
    secret = 'fake-user fake-password 192.0.2.33 2001:db8::1'
    sdp = 'a=candidate:1 1 udp 1 192.0.2.33 1234 typ host\r\na=candidate:2 1 udp 1 abc.local 4321 typ host\r\na=ice-pwd:' + secret
    peer = SimpleNamespace(localDescription=SimpleNamespace(sdp=sdp))
    assert candidates(sdp) == {'host': 1, 'mdns': 1}
    logger = logging.getLogger('ice-test')
    with caplog.at_level(logging.INFO, logger='ice-test'):
        for session in ('a', 'b'):
            diag = IceDiagnostic(logger, peer, {'sdp': sdp}, session)
            diag.state('checking')
            diag.browser('ice-diag:{"local":"host","remote":"relay","currentRoundTripTime":0.2,"secret":"' + secret + '"}')
    for value in ('fake-user', 'fake-password', '192.0.2.33', '2001:db8::1', '1234', '4321', 'abc.local'):
        assert value not in caplog.text
    assert len(caplog.records) == 4
    assert safe_browser('ice-diag:{"local":[],"remote":{}}')['local'] == 'unknown'

def test_all_new_log_lines_reject_secrets_and_untrusted_fields(caplog):
    secret = '192.0.2.177 2001:db8::15 54321 fake-turn-user fake-turn-password'
    candidate = SimpleNamespace(type='relay', transport='udp', host=secret, port=54321)
    pair = SimpleNamespace(local_candidate=candidate, remote_candidate=candidate)
    ice = SimpleNamespace(_connection=SimpleNamespace(_nominated={1: pair}))
    peer = SimpleNamespace(sctp=SimpleNamespace(transport=SimpleNamespace(transport=ice)),
                           localDescription=SimpleNamespace(sdp='a=candidate:1 1 udp 1 192.0.2.177 54321 typ relay\r\na=ice-ufrag:fake-turn-user'))
    logger = logging.getLogger('ice-test-all')
    diagnostic = IceDiagnostic(logger, peer, {'sdp': peer.localDescription.sdp}, 'opaque')
    with caplog.at_level(logging.INFO, logger='ice-test-all'):
        for state in ('gathering', 'complete', 'checking', 'connected', 'failed', 'closed', secret):
            diagnostic.state(state)
        diagnostic.browser('ice-diag:' + __import__('json').dumps({'local': secret, 'remote': secret,
                           'currentRoundTripTime': secret, 'extra': secret}))
    assert sum('event=ice.diagnostico' in record.getMessage() for record in caplog.records) == 8
    for record in caplog.records:
        for item in secret.split():
            assert item not in record.getMessage()

def test_snapshot_checklist_and_mdns_do_not_disclose_addresses(caplog):
    from enum import Enum
    class State(Enum): SUCCEEDED = 3
    secret = '198.51.100.77'
    local = SimpleNamespace(type='host', host=secret, port=8877)
    remote = SimpleNamespace(type='host', host='private.local', _network_host=secret, port=8877)
    pair = SimpleNamespace(local_candidate=local, remote_candidate=remote, state=State.SUCCEEDED,
                           nominated=True, stats=SimpleNamespace(requests_sent=4, responses_received=3))
    conn = SimpleNamespace(_nominated={1: pair}, _check_list=[pair], _remote_candidates=[remote], _remote_candidates_resolving=0)
    peer = SimpleNamespace(sctp=SimpleNamespace(transport=SimpleNamespace(transport=SimpleNamespace(_connection=conn))),
        localDescription=SimpleNamespace(sdp=''))
    sdp = 'a=candidate:1 1 udp 1 private.local 8877 typ host\r\na=candidate:2 1 udp 1 missing.local 8877 typ host'
    diagnostic = IceDiagnostic(logging.getLogger('ice-extra'), peer, {'sdp': sdp}, 'opaque')
    with caplog.at_level(logging.INFO, logger='ice-extra'):
        diagnostic.state('connected')
    assert 'succeeded' in caplog.text and 'requests_sent' in caplog.text and 'resolvidos' in caplog.text
    for value in (secret, 'private.local', 'missing.local', '8877'):
        assert value not in caplog.text

def test_browser_checklist_accepts_only_allowlisted_fields(caplog):
    import json
    secret = '198.51.100.77 8877 fake-user fake-password private.local'
    raw = {'local': 'host', 'remote': 'relay', 'candidateCounts': {'host': 2, 'mdns': 1, secret: 9},
           'pairs': [{'local': 'host', 'remote': 'relay', 'state': 'failed', 'nominated': False,
                      'requestsSent': 4, 'responsesReceived': 0, 'address': secret},
                     {'local': secret, 'remote': secret, 'state': secret, 'requestsSent': secret}]}
    diagnostic = IceDiagnostic(logging.getLogger('browser-extra'), SimpleNamespace(), {}, 'opaque')
    with caplog.at_level(logging.INFO, logger='browser-extra'):
        diagnostic.browser('ice-diag:' + json.dumps(raw))
    assert 'requestsSent' in caplog.text and 'failed' in caplog.text
    for value in secret.split():
        assert value not in caplog.text

def test_ice_events_survive_diagnostic_exceptions(monkeypatch):
    import pytest
    diagnostic = IceDiagnostic(logging.getLogger('fault'), SimpleNamespace(), {}, 'opaque')
    for error in (RuntimeError('private'), KeyError('private')):
        def fail(_state, error=error):
            raise error
        monkeypatch.setattr(diagnostic, 'emit', fail)
        diagnostic.state('connected')
    assert 'connected' in diagnostic.times


def test_browser_diagnostic_limits_size_and_pairs():
    import json
    payload = 'ice-diag:' + json.dumps({'pairs': [{'local': 'host'} for _ in range(70)]})
    parsed = safe_browser(payload)
    assert len(parsed['pairs']) == 64
    assert parsed['pairs_truncated'] is True
    assert safe_browser('ice-diag:' + 'x' * 8192) is None

def test_diagnostic_failure_does_not_interrupt_ice_event(monkeypatch):
    from pyee import EventEmitter
    diagnostic = IceDiagnostic(logging.getLogger('fault'), SimpleNamespace(), {}, 'opaque')
    emitter = EventEmitter()
    for error in (RuntimeError('private'), KeyError('private')):
        observed = []
        monkeypatch.setattr(diagnostic, 'emit', lambda state, error=error: (_ for _ in ()).throw(error))
        emitter.remove_all_listeners('iceconnectionstatechange')
        emitter.on('iceconnectionstatechange', lambda: diagnostic.state('connected'))
        emitter.on('iceconnectionstatechange', lambda: observed.append('connected'))
        emitter.emit('iceconnectionstatechange')
        assert observed == ['connected']


def test_decoder_metrics_and_interval_summary(monkeypatch, caplog):
    import json
    clock = iter([100, 110, 120])
    monkeypatch.setattr('consoleagent.ice_diagnostics.time.monotonic', lambda: next(clock))
    diagnostic = IceDiagnostic(logging.getLogger('decoder'), SimpleNamespace(), {}, 'opaque')
    with caplog.at_level(logging.INFO, logger='decoder'):
        diagnostic.browser('ice-diag:' + json.dumps({'framesDecoded': 100, 'totalInterFrameDelay': 2, 'totalFreezesDuration': 1, 'decoderImplementation': 'FFmpeg', 'model': 'POCO C85', 'avc1.42001f': {'supported': True, 'secret': 'private'}}))
        diagnostic.browser('ice-diag:' + json.dumps({'framesDecoded': 200, 'totalInterFrameDelay': 4, 'totalFreezesDuration': 1.5, 'powerEfficientDecoder': False, 'framesReceived': 210}))
    assert 'freeze_ms_por_min=3000.0' in caplog.text
    assert 'atraso_medio_quadro_ms=20.0' in caplog.text
    assert 'POCO C85' in caplog.text and 'FFmpeg' in caplog.text
    assert 'private' not in caplog.text
    assert safe_browser('ice-diag:' + json.dumps({'model': '192.0.2.4', 'decoderImplementation': 'private', 'platform': 'private'})).get('model') is None


def test_device_limits_model_and_canonical_decoder():
    import json
    def parse(**values):
        return safe_browser('ice-diag:' + json.dumps(values))
    for invalid in (0, 1025, 1.5, True, 1e15):
        assert 'hardwareConcurrency' not in parse(hardwareConcurrency=invalid)
    for invalid in (0, 0.24, 8.1, True, 1e15):
        assert 'deviceMemory' not in parse(deviceMemory=invalid)
    assert parse(hardwareConcurrency=1024, deviceMemory=0.25)['hardwareConcurrency'] == 1024
    assert parse(deviceMemory=8)['deviceMemory'] == 8
    for model in ('POCO C85\n', 'A' * 33, 'abcdef12', 'AbCdEfGhIjKl', 'three free words', 'model12345678'):
        assert 'model' not in parse(model=model)
    assert parse(model='POCO C85')['model'] == 'POCO C85'
    assert parse(decoderImplementation='fFmPeG')['decoderImplementation'] == 'FFmpeg'
    assert safe_browser('ice-diag:' + json.dumps({'model': 'x' * 4096})) is None
