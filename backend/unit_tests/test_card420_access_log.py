import logging
import re
import asyncio
from types import SimpleNamespace


def test_access_formatter_includes_date_and_time(monkeypatch):
    from app import main
    handler = logging.StreamHandler()
    monkeypatch.setattr(logging.getLogger('uvicorn.access'), 'handlers', [handler])
    main._configure_access_logging()
    record = logging.LogRecord('uvicorn.access', logging.INFO, '', 0, '%s - "%s %s HTTP/%s" %d',
                               ('127.0.0.1:1', 'GET', '/health', '1.1', 200), None)
    assert re.match(r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} ', handler.format(record))


def test_video_request_logs_pool_origin_and_duration(caplog):
    from app import main
    request = SimpleNamespace(method='POST', url=SimpleNamespace(path='/sessions/id/webrtc'),
                              scope={}, state=SimpleNamespace(video_failure_origin='db_pool'))
    async def next_handler(_):
        return SimpleNamespace(status_code=503)
    caplog.set_level(logging.INFO, logger='locaplay')
    response = asyncio.run(main.slow_request_middleware(request, next_handler))
    assert response.status_code == 503
    assert 'status=503 origin=db_pool duration_ms=' in caplog.text


def test_recovery_endpoint_timing_uses_route_template(caplog):
    from app import main
    request = SimpleNamespace(method='POST', url=SimpleNamespace(path='/sessions/private-id/video-ready'),
                              scope={'route': SimpleNamespace(path='/sessions/{sid}/video-ready')},
                              state=SimpleNamespace())
    async def next_handler(_):
        return SimpleNamespace(status_code=200)
    caplog.set_level(logging.INFO, logger='locaplay')
    asyncio.run(main.slow_request_middleware(request, next_handler))
    assert 'event=video.request etapa=video_ready status=200 duration_ms=' in caplog.text
    assert 'private-id' not in caplog.text
