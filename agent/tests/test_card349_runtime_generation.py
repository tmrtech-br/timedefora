"""Reserva/preparo/sessão sem guard começa em zero, sem equiparar ao ACK."""
from datetime import datetime, timezone
from types import SimpleNamespace

from test_job_isolation import runtime, target


def test_standard_prepare_confirms_runtime_generation_independently_from_ack(monkeypatch):
    from app.services.spectator_authority import confirm_generation
    rt, _ = runtime(monkeypatch)
    assert not rt.cfg.screen_guard_enabled
    assert rt.start_job(target(), 'prepare', {'slug': 'jogo', 'reservation_id': 'reserva'}).state == 'ok'
    assert rt.start_session('sessao')[0]
    try:
        status = rt.stream_status()
        assert status['video_generation'] == 0
        calls = []
        session = dict(id='sessao', status='active', console_video_generation=1,
                       agent_video_generation=None, agent_video_observed_at=None)
        confirm_generation(SimpleNamespace(execute=lambda sql, params: calls.append(params)),
                           session, status, datetime.now(timezone.utc))
        assert calls and calls[0][0] == rt.video_generation
        assert session['console_video_generation'] == 1
    finally:
        rt.revoke('sessao')
