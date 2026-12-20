"""Testes M-004: diagnóstico em sessão, contexto técnico, anexos privados, retenção e LGPD."""
import io
from datetime import datetime, timedelta

import pytest
from PIL import Image
from PIL.TiffImagePlugin import IFDRational

from app.core import timeutil
from app.core.db import one, tx
from app.services import support_attachments
from conftest import admin_api, at, login, make_user


def _make_jpeg_with_exif(width: int = 64, height: int = 48) -> bytes:
    img = Image.new('RGB', (width, height), color=(120, 40, 200))
    exif = Image.Exif()
    exif[0x010F] = 'CameraSecreta'  # Make
    exif[0x8825] = {
        1: 'S',  # GPSLatitudeRef
        2: (IFDRational(23, 1), IFDRational(32, 1), IFDRational(0, 1)),  # GPSLatitude
    }  # GPSInfo
    buf = io.BytesIO()
    img.save(buf, format='JPEG', exif=exif.tobytes())
    return buf.getvalue()


def _make_png(width: int = 32, height: int = 32) -> bytes:
    img = Image.new('RGBA', (width, height), color=(10, 200, 120, 255))
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


def _start_active_session(api, world) -> tuple[str, str]:
    r = api.post('/reservations', json={
        'game_id': str(world['game']['id']),
        'minutes': 30,
        'mode': 'scheduled',
        'start_at': at(2, 8, 0).isoformat(),
        'accept_policy': True,
    })
    assert r.status_code == 201, r.text
    rid = r.json()['id']
    pay = api.post(f'/reservations/{rid}/checkout', json={'method': 'pix'})
    assert pay.status_code == 200, pay.text
    pid = pay.json()['payment_id']
    assert api.post(f'/payments/simulated/{pid}/notify', json={'outcome': 'approved'}).status_code == 200

    # Avança para o horário da reserva e entra na sessão
    timeutil.set_now(at(2, 8, 1))
    from app import worker
    worker.tick()
    j = api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert j.status_code == 200, j.text
    return rid, j.json()['session_id']


def test_session_ticket_keeps_session_active_and_discards_forbidden_data(world, tmp_path, monkeypatch):
    monkeypatch.setenv('SUPPORT_ATTACHMENTS_DIR', str(tmp_path))
    u = make_user('jog_m004')
    api = login(u)
    rid, sid = _start_active_session(api, world)

    # Prepara amostra conhecida do servidor em console_health_samples para o console da reserva
    srv_checked_at = at(2, 8, 5)
    with tx() as conn:
        conn.execute('delete from console_health_samples where console_id=%s', (world['console']['id'],))
        conn.execute(
            '''insert into console_health_samples(console_id, agent_id, status, fps, rtt_ms, checked_at)
               values (%s, %s, %s, %s, %s, %s)''',
            (world['console']['id'], world['agent']['id'], 'degraded', 45, 32, srv_checked_at),
        )

    # Sem technical_context durante sessão -> 422
    bad = api.post('/support/tickets', json={
        'subject': 'Sessão travando',
        'category': 'sessao',
        'message': 'Imagem congelou aqui.',
        'reservation_id': rid,
    })
    assert bad.status_code == 422

    # Com dados proibidos misturados -> aceita e descarta os proibidos
    ok = api.post('/support/tickets', json={
        'subject': 'Sessão travando',
        'category': 'sessao',
        'message': 'Imagem congelou aqui.',
        'reservation_id': rid,
        'technical_context': {
            'session_id': sid,
            'reservation_id': rid,
            'game': 'GTA VI',
            'console_name': 'PS5 nº 01',
            'input_device': 'gamepad',
            'simulated': True,
            'input_token': 'segredo-token',
            'cookie': 'lp_session=xyz',
            'psn_id': 'psn_secret_123',
            'ip': '192.168.1.50',
            'sdp': 'v=0\no=- 123 2 IN IP4 127.0.0.1\nm=video 9 UDP/TLS/RTP/SAVPF 96',
            'webrtc': {'fps': 60, 'rtt_ms': 18, 'ip': '10.0.0.1'},
            'console_health': {'status': 'offline', 'fps': 1, 'rtt_ms': 999},
            'diagnostic': {
                'summary': 'Latência normal em 18 ms às 10:30:45',
                'axes': {
                    'rede': {'status': 'ok', 'detail': '192.168.0.10'},
                    'video': {'status': 'ok', 'detail': '2001:db8::1'},
                    'audio': {'status': 'ok', 'detail': 'Sem falhas às 10:30:45'},
                },
            },
        },
    })
    assert ok.status_code == 201, ok.text
    tid = ok.json()['id']

    detail = api.get(f'/support/tickets/{tid}').json()
    ctx = detail['technical_context']
    assert ctx['game'] == 'GTA VI'
    assert ctx['webrtc'] == {'fps': 60, 'rtt_ms': 18}
    assert 'console_health' in ctx
    assert ctx['console_health']['status'] == 'degraded'
    assert ctx['console_health']['fps'] == 45
    assert ctx['console_health']['rtt_ms'] == 32
    assert datetime.fromisoformat(ctx['console_health']['checked_at']) == srv_checked_at
    assert ctx['console_health'] != {'status': 'offline', 'fps': 1, 'rtt_ms': 999}
    for forbidden_key in ('input_token', 'cookie', 'psn_id', 'ip', 'sdp'):
        assert forbidden_key not in ctx
    assert 'ip' not in ctx['webrtc']
    # IPv4 e IPv6 dentro de string são descartados, mas horários legítimos (10:30:45) são preservados
    assert ctx['diagnostic']['summary'] == 'Latência normal em 18 ms às 10:30:45'
    axes = ctx.get('diagnostic', {}).get('axes') or {}
    assert axes['rede'] == {'status': 'ok'}
    assert axes['video'] == {'status': 'ok'}
    assert axes['audio']['detail'] == 'Sem falhas às 10:30:45'

    # console_health do servidor sempre prevalece sobre a enviada pelo cliente
    sanitized_srv = support_attachments.sanitize_technical_context(
        {'console_health': {'status': 'offline', 'fps': 0, 'rtt_ms': 999}},
        console_health={'status': 'online', 'fps': 60, 'rtt_ms': 12, 'checked_at': at(2, 8, 5)},
    )
    assert sanitized_srv['console_health']['status'] == 'online'
    assert sanitized_srv['console_health']['fps'] == 60
    assert sanitized_srv['console_health']['rtt_ms'] == 12
    assert sanitized_srv['console_health']['checked_at'] == at(2, 8, 5).isoformat()

    # Sessão continua ativa
    with tx() as conn:
        gs = one(conn, 'select status from game_sessions where id=%s', (sid,))
    assert gs['status'] == 'active'


def test_attachments_security_validation_exif_and_idor(tmp_path, monkeypatch):
    monkeypatch.setattr(support_attachments.settings, 'support_attachments_dir', str(tmp_path))
    u1 = make_user('autor1')
    u2 = make_user('intruso2')
    api1 = login(u1)
    api2 = login(u2)
    staff_api, _ = admin_api('operador_m004', role='operator')

    t = api1.post('/support/tickets', json={
        'subject': 'Erro na imagem',
        'category': 'tecnico',
        'message': 'Segue print do problema.',
    })
    assert t.status_code == 201
    tid = t.json()['id']

    # Rejeita SVG disfarçado de PNG
    r_svg = api1.c.post(
        f'/support/tickets/{tid}/attachments',
        files={'file': ('fake.png', b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', 'image/png')},
        headers=api1._h(),
    )
    assert r_svg.status_code == 400

    # Rejeita executável disfarçado de JPEG
    r_exe = api1.c.post(
        f'/support/tickets/{tid}/attachments',
        files={'file': ('evil.jpg', b'MZ\x90\x00\x03\x00\x00\x00PE_FAKE', 'image/jpeg')},
        headers=api1._h(),
    )
    assert r_exe.status_code == 400

    # Rejeita > 1 MB
    r_big = api1.c.post(
        f'/support/tickets/{tid}/attachments',
        files={'file': ('big.png', b'0' * (1024 * 1024 + 10), 'image/png')},
        headers=api1._h(),
    )
    assert r_big.status_code == 400

    # Rejeita imagem acima da dimensão máxima (4096)
    huge_img = Image.new('RGB', (4097, 10), color=(0, 0, 0))
    huge_buf = io.BytesIO()
    huge_img.save(huge_buf, format='PNG')
    r_dim = api1.c.post(
        f'/support/tickets/{tid}/attachments',
        files={'file': ('huge.png', huge_buf.getvalue(), 'image/png')},
        headers=api1._h(),
    )
    assert r_dim.status_code == 400

    # Envia JPEG com EXIF/GPS -> aceita, regrava e remove EXIF
    jpeg_exif = _make_jpeg_with_exif()
    up1 = api1.c.post(
        f'/support/tickets/{tid}/attachments',
        files={'file': ('../../meu_nome_original.jpg', jpeg_exif, 'image/jpeg')},
        headers=api1._h(),
    )
    assert up1.status_code == 201, up1.text
    aid = up1.json()['id']
    assert 'storage_key' not in up1.json()

    # Autor baixa com Cache-Control: no-store
    dl1 = api1.get(f'/support/attachments/{aid}')
    assert dl1.status_code == 200
    assert dl1.headers.get('cache-control') == 'no-store'
    assert dl1.headers.get('x-content-type-options') == 'nosniff'
    with Image.open(io.BytesIO(dl1.content)) as clean_img:
        assert len(clean_img.getexif()) == 0
        assert 'exif' not in clean_img.info

    # Outro usuário recebe 404 (IDOR bloqueado)
    assert api2.get(f'/support/attachments/{aid}').status_code == 404

    # Equipe autorizada consegue baixar
    assert staff_api.get(f'/support/attachments/{aid}').status_code == 200

    # Limite de 3 imagens por chamado
    png = _make_png()
    assert api1.c.post(f'/support/tickets/{tid}/attachments', files={'file': ('2.png', png, 'image/png')}, headers=api1._h()).status_code == 201
    assert api1.c.post(f'/support/tickets/{tid}/attachments', files={'file': ('3.png', png, 'image/png')}, headers=api1._h()).status_code == 201
    r_4th = api1.c.post(f'/support/tickets/{tid}/attachments', files={'file': ('4.png', png, 'image/png')}, headers=api1._h())
    assert r_4th.status_code == 400


def test_retention_purge_retry_and_lgpd_export_deletion(freeze, tmp_path, monkeypatch):
    monkeypatch.setattr(support_attachments.settings, 'support_attachments_dir', str(tmp_path))
    freeze(at(1, 10, 0))
    u = make_user('lgpd_user')
    api = login(u)
    adm, _ = admin_api('adm_m004', role='superadmin')

    # Validação do parâmetro no servidor (0 inválido, 7 válido)
    assert adm.put('/admin/settings/support_attachment_retention_days', json={'value': 0, 'reason': 'teste'}).status_code == 422
    assert adm.put('/admin/settings/support_attachment_retention_days', json={'value': 7, 'reason': 'teste'}).status_code == 200

    t1 = api.post('/support/tickets', json={'subject': 'Chamado 1', 'category': 'geral', 'message': 'Ajuda aqui'}).json()['id']
    a1 = api.c.post(f'/support/tickets/{t1}/attachments', files={'file': ('a.png', _make_png(), 'image/png')}, headers=api._h()).json()['id']

    # Exportação LGPD lista metadados do anexo
    exp = api.get('/me/export').json()
    assert len(exp['anexos_suporte']) == 1
    assert exp['anexos_suporte'][0]['id'] == a1
    assert 'storage_key' not in exp['anexos_suporte'][0]

    # Fecha chamado no dia 1
    assert adm.patch(f'/support/tickets/{t1}' if False else f'/admin/support/tickets/{t1}', json={'status': 'closed'}).status_code == 200

    # Antes de 7 dias não apaga
    freeze(at(1, 10, 0) + timedelta(days=6))
    assert support_attachments.purge_expired() == 0

    # Falha ao apagar no storage -> não marca purged_at, tenta de novo depois
    freeze(at(1, 10, 0) + timedelta(days=8))
    orig_delete = support_attachments.delete_object
    monkeypatch.setattr(support_attachments, 'delete_object', lambda _k: (_ for _ in ()).throw(RuntimeError('falha temporaria')))
    assert support_attachments.purge_expired() == 0
    assert api.get(f'/support/attachments/{a1}').status_code == 404
    with tx() as conn:
        pending = one(conn, 'select purged_at, storage_key from support_attachments where id=%s', (a1,))
    assert pending['purged_at'] is not None
    assert (tmp_path / pending['storage_key']).is_file()

    # Recupera e executa novamente -> apaga e fica idempotente
    monkeypatch.setattr(support_attachments, 'delete_object', orig_delete)
    assert support_attachments.purge_expired() == 1
    assert support_attachments.purge_expired() == 0
    assert api.get(f'/support/attachments/{a1}').status_code == 404
    assert not (tmp_path / pending['storage_key']).exists()
    with tx() as conn:
        assert one(conn, 'select storage_key from support_attachments where id=%s', (a1,))['storage_key'] == ''

    # Novo chamado + anexo do usuário + anexo da equipe -> exclusão LGPD apaga ambos e marca purged_at
    t2 = api.post('/support/tickets', json={'subject': 'Chamado 2', 'category': 'geral', 'message': 'Outro anexo'}).json()['id']
    a2 = api.c.post(f'/support/tickets/{t2}/attachments', files={'file': ('b.png', _make_png(), 'image/png')}, headers=api._h()).json()['id']
    a2_staff = adm.c.post(f'/support/tickets/{t2}/attachments', files={'file': ('staff.png', _make_png(), 'image/png')}, headers=adm._h()).json()['id']
    with tx() as conn:
        row2 = one(conn, 'select storage_key from support_attachments where id=%s', (a2,))
        row2_staff = one(conn, 'select storage_key from support_attachments where id=%s', (a2_staff,))
    assert (tmp_path / row2['storage_key']).is_file()
    assert (tmp_path / row2_staff['storage_key']).is_file()

    from uuid import uuid4
    from app.services.account_deletion import process_cleanup
    res = api.post('/me/deletion', json={'current_password': u['password'],
        'confirmed': True, 'idempotency_key': str(uuid4())})
    assert res.status_code == 202, res.text
    assert (tmp_path / row2['storage_key']).exists()  # Efeito externo só após commit.
    process_cleanup()
    assert not (tmp_path / row2['storage_key']).exists()
    assert not (tmp_path / row2_staff['storage_key']).exists()
    with tx() as conn:
        after = one(conn, 'select purged_at from support_attachments where id=%s', (a2,))
        after_staff = one(conn, 'select purged_at from support_attachments where id=%s', (a2_staff,))
    assert after['purged_at'] is not None
    assert after_staff['purged_at'] is not None


@pytest.mark.parametrize('env_name', ['staging', 'production'])
def test_production_without_supabase_disables_attachments_gracefully(monkeypatch, env_name):
    monkeypatch.setattr(support_attachments.settings, 'env', env_name)
    monkeypatch.setattr(support_attachments.settings, 'supabase_url', '')
    monkeypatch.setattr(support_attachments.settings, 'supabase_service_role_key', '')

    u = make_user('prod_user')
    api = login(u)
    t = api.post('/support/tickets', json={'subject': 'Dúvida', 'category': 'geral', 'message': 'Posso abrir chamado?'}).json()
    assert 'id' in t

    up = api.c.post(
        f"/support/tickets/{t['id']}/attachments",
        files={'file': ('a.png', _make_png(), 'image/png')},
        headers=api._h(),
    )
    assert up.status_code == 503
    assert up.json()['code'] == 'attachments_unavailable'
