from test_job_isolation import runtime, target


def test_preparation_and_continuation_do_not_increment_session_generation(monkeypatch):
    rt, link = runtime(monkeypatch)
    rt.start_job(target(), 'prepare', {'slug': 'a'})
    assert rt.video_generation == 0
    assert rt.start_session('s1')[0]
    assert rt.video_generation == 0
    rt.revoke('s1')
    assert rt.start_session('s2')[0]
    assert rt.video_generation == 0
    rt.revoke('s2')


def test_only_real_reconnect_increments_generation_and_rejoin_preserves_it(monkeypatch):
    rt, link = runtime(monkeypatch)
    rt.start_job(target(), 'connect')
    assert rt.start_session('s1')[0]
    try:
        link.stop()
        rt.start_job(target(), 'connect')
        assert rt.video_generation == 1
        rt.revoke('s1')
        assert rt.start_session('s1')[0]
        assert rt.video_generation == 1
    finally:
        rt.revoke('s1')
