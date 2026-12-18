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
    assert len(caplog.records) == 8
    for record in caplog.records:
        for item in secret.split():
            assert item not in record.getMessage()
