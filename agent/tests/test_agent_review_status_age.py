import time
from test_job_isolation import runtime, target


def test_status_exposes_frame_age_even_before_stale_threshold(monkeypatch):
    rt, link = runtime(monkeypatch)
    rt.start_job(target(), 'connect')
    assert rt.start_session('s1')[0]
    try:
        monkeypatch.setattr(link, 'last_video_at', time.monotonic() - 3, raising=False)
        state = rt.stream_status()
        assert state['streaming'] is True
        assert 3 <= state['last_video_age_seconds'] < 4
    finally:
        rt.revoke('s1')
