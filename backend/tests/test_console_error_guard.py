"""BUG-0042: integração reservada à CI, usando somente banco descartável."""
import base64
import io
from datetime import timedelta

from PIL import Image

from app import seed
from app.core.db import one, tx
from app.services import sessions, support_attachments
from conftest import at, admin_api, login, make_user
from test_console_reconnect import active, confirm_video, row


def enable():
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('console_error_guard_enabled','true')")


def observe(sid, now, result, seconds=0, **extra):
    sessions.apply_console_status(sid, dict(session_id=sid, session_active=True, streaming=True,
        console_error=dict(result=result, seconds=seconds, **extra)), now)


def test_seed_restores_staff_diagnostic_template_without_overwriting_edits():
    with tx() as conn:
        conn.execute("delete from notification_templates where code='staff_console_diagnostic'")
        seed.base(conn)
        templates = conn.execute("""select channel,subject,body_text from notification_templates
            where code='staff_console_diagnostic'""").fetchall()
        assert len(templates) == 1
        assert templates[0]['channel'] == 'in_app'
        assert '24 horas' in templates[0]['body_text']
        conn.execute("""update notification_templates set subject='Título personalizado pela equipe'
            where code='staff_console_diagnostic' and channel='in_app'""")
        seed.base(conn)
        restored = conn.execute("""select channel,subject from notification_templates
            where code='staff_console_diagnostic'""").fetchall()
        assert restored == [{'channel': 'in_app', 'subject': 'Título personalizado pela equipe'}]
        conn.execute("delete from notification_templates where code='staff_console_diagnostic'")
        seed.base(conn)


def test_confirmed_error_pauses_and_ok_credits_once(world, freeze):
    api, _, sid = active(world, freeze)
    enable()
    now = freeze(at(2, 8, 5))
    observe(sid, now, 'erro_confirmado', 10)
    assert row(sid)['console_down_since'] == now - timedelta(seconds=10)
    assert row(sid)['console_reconnect_deadline'] == now + timedelta(seconds=110)
    now = freeze(now + timedelta(seconds=20))
    observe(sid, now, 'ok')
    observe(sid, now, 'ok')
    # Agent recovery alone does not resume billing; the browser must see video.
    assert row(sid)['console_down_since'] is not None
    assert row(sid)['contract_ends_at'] == at(2, 8, 30)
    confirm_video(api, sid)
    confirm_video(api, sid)  # duplicate confirmation cannot credit twice
    assert row(sid)['console_down_since'] is None
    assert row(sid)['contract_ends_at'] == at(2, 8, 30) + timedelta(seconds=30)


def test_timeout_keeps_both_choices_and_never_refunds_automatically(world, freeze):
    api, rid, sid = active(world, freeze)
    enable()
    now = freeze(at(2, 8, 5))
    observe(sid, now, 'erro_confirmado')
    now = freeze(now + timedelta(seconds=120))
    observe(sid, now, 'erro_confirmado', 120)
    assert row(sid)['end_reason'] == 'failure'
    with tx() as conn:
        assert one(conn, 'select count(*) n from refunds')['n'] == 0
    options = api.get(f'/reservations/{rid}/recovery')
    assert options.status_code == 200
    assert options.json()['refund_cents'] > 0 and options.json()['minutes'] > 0
    assert options.json()['suggestions']


def test_inconclusive_screenshot_is_staff_only_and_expires(world, freeze, monkeypatch):
    api, _, sid = active(world, freeze)
    admin, staff = admin_api('diagnostic_staff')
    outsider = login(make_user('diagnostic_other'))
    enable()
    stored = {}
    monkeypatch.setattr(support_attachments, 'save_object', lambda key, raw, mime: stored.update({key: raw}))
    monkeypatch.setattr(support_attachments, 'read_object', lambda key: stored[key])
    monkeypatch.setattr(support_attachments, 'delete_object', lambda key: stored.pop(key, None))
    png = io.BytesIO()
    Image.new('RGB', (80, 80), 'gray').save(png, format='PNG')
    now = freeze(at(2, 8, 5))
    observe(sid, now, 'inconclusivo', screenshot=base64.b64encode(png.getvalue()).decode())
    assert row(sid)['console_down_since'] is None
    with tx() as conn:
        attachment = one(conn, 'select * from support_attachments')
        assert attachment['staff_only'] is True
        assert attachment['expires_at'] == now + timedelta(hours=24)
        notices = conn.execute("select user_id from notifications where event_code='staff_console_diagnostic'").fetchall()
        assert notices and all(str(n['user_id']) == str(staff['id']) for n in notices)
    path = f"/support/attachments/{attachment['id']}"
    assert api.get(path).status_code == 404
    assert outsider.get(path).status_code == 404
    assert api.get(f"/support/tickets/{attachment['ticket_id']}").json()['attachments'] == []
    assert admin.get(path).status_code == 200
    assert len(admin.get(f"/admin/support/tickets/{attachment['ticket_id']}").json()['attachments']) == 1
    observe(sid, freeze(now+timedelta(seconds=1)), 'inconclusivo', screenshot=base64.b64encode(png.getvalue()).decode())
    assert len(stored) == 1
    freeze(now + timedelta(hours=24))
    assert admin.get(path).status_code == 404
    assert support_attachments.purge_expired() == 1
    assert stored == {}
