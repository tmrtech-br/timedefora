import logging
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def test_rotating_log_has_full_date_context_and_excludes_unstructured_secrets(tmp_path):
    from consoleagent.telemetry import configure_file_logging, event
    handler = configure_file_logging(tmp_path, max_bytes=350, backup_count=2)
    try:
        for i in range(25):
            event('prepare.requested', console_id='console-1', slug='game-a', reservation_id='12345678-abcd')
        logging.getLogger('consoleagent.links').warning('token=secret online_id=private 192.168.8.20')
        handler.flush()
        files = list(tmp_path.glob('agent.log*'))
        assert 1 <= len(files) <= 3
        text = ''.join(p.read_text(encoding='utf-8') for p in files)
        assert re.search(r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}', text)
        assert 'console_id=console-1' in text and 'slug=game-a' in text and 'reservation=12345678' in text
        assert all(secret not in text for secret in ('secret', 'private', '192.168.8.20', 'abcd'))
    finally:
        logging.getLogger().removeHandler(handler)
        handler.close()


def test_logging_configuration_is_idempotent(tmp_path):
    from consoleagent.telemetry import configure_file_logging
    first = configure_file_logging(tmp_path)
    try:
        assert configure_file_logging(tmp_path) is first
    finally:
        logging.getLogger().removeHandler(first)
        first.close()


def test_event_records_generation_duration_without_arbitrary_fields(caplog):
    from consoleagent.telemetry import event
    caplog.set_level(logging.INFO, logger='consoleagent.lifecycle')
    event('stream.test.finished', session_id='12345678-private', result='refused', generation=3, duration_ms=125)
    message = caplog.records[-1].getMessage()
    assert 'session=12345678 ' in message
    assert 'generation=3' in message and 'duration_ms=125' in message
    assert 'private' not in message


def test_stop_keeps_session_context_after_runtime_revokes_it(caplog):
    from fastapi.testclient import TestClient
    from consoleagent.server import create_app
    from consoleagent.runtime import Deps
    from test_psn_revisao import FlakyPsnLink, cfg
    link = FlakyPsnLink(0)
    link._on = True
    client = TestClient(create_app(cfg(), deps=Deps(link=link)))
    headers = {'Authorization': 'Bearer t'}
    caplog.set_level(logging.INFO, logger='consoleagent.lifecycle')
    assert client.post('/v1/consoles/c1/stream/start', json={'session_id': '12345678-abcd'}, headers=headers).json()['ok']
    client.post('/v1/consoles/c1/stream/stop', json={'session_id': '12345678-abcd'}, headers=headers)
    messages = [r.getMessage() for r in caplog.records if 'event=stop.' in r.getMessage()]
    assert len(messages) == 2
    assert all('session=12345678 ' in m and 'console_id=c1' in m and 'abcd' not in m for m in messages)
    stages = [r.getMessage() for r in caplog.records if 'event=remoteplay.stop.' in r.getMessage()]
    assert any('event=remoteplay.stop.started' in m and 'session=12345678 ' in m for m in stages)
    assert any('event=remoteplay.stop.finished' in m and 'duration_ms=' in m and 'generation=' in m for m in stages)
