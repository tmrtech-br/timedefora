import logging

from remoteplay.psn.private_logs import private_ps5_logs


def test_library_does_not_dump_ecdh_or_launch_secrets(caplog):
    from pyremoteplay.crypt import StreamECDH
    from pyremoteplay.stream_packets import get_launch_spec
    from pyremoteplay.const import Resolution, FPS, Quality, StreamType
    with caplog.at_level(logging.DEBUG):
        with private_ps5_logs():
            StreamECDH(handshake=b'SECRET-HANDSHAKE!')
            get_launch_spec(b'SECRET-HANDSHAKE!', 'PS5', Resolution.RESOLUTION_720P,
                            FPS.LOW, Quality.MEDIUM, StreamType.H264, False, 1, 1200)
            logging.getLogger('httpx').debug('SECRET-TOKEN account=42 DUID IP 192.0.2.10')
        logging.getLogger('pyremoteplay.crypt').debug('restored')
    assert 'SECRET' not in caplog.text and '192.0.2' not in caplog.text
    assert 'Handshake Key' not in caplog.text and 'Launch Spec JSON' not in caplog.text
    assert 'restored' in caplog.text
