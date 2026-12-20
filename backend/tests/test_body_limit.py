"""Teto global do corpo HTTP na API real (com banco): rotas públicas, uploads legítimos e exceções documentadas."""
import io
import json
import os
import uuid

import pytest
from PIL import Image

from app.core.body_limit import DEFAULT_MAX_BODY_BYTES, KIB, MIB, MULTIPART_OVERHEAD
from app.core.db import one, tx
from app.routers import me
from app.services import support_attachments
from conftest import Api, admin_api, login, make_user

SECRET = 'SEGREDO-NAO-PODE-VOLTAR-NA-RESPOSTA'
JSON_HEADERS = {'content-type': 'application/json'}


def registration(**extra):
    return dict(full_name='Pessoa Teste', username='limite_corpo', email='limite@example.test',
                password='Abcdef123!', password_confirm='Abcdef123!', accept_terms=True, accept_privacy=True,
                confirm_adult=True, **extra)


def noise_png(side: int = 160) -> bytes:
    """PNG de ruído aleatório (incompressível): ~77 KB, acima do teto padrão de 64 KiB."""
    buf = io.BytesIO()
    Image.frombytes('RGB', (side, side), os.urandom(side * side * 3)).save(buf, format='PNG')
    return buf.getvalue()


def assert_413(response):
    assert response.status_code == 413, response.text[:200]
    assert response.json()['code'] == 'payload_too_large'
    assert set(response.json()) == {'detail', 'code'}
    assert SECRET not in response.text


def user_count():
    with tx() as conn:
        return one(conn, 'select count(*) n from users')['n']


# ----------------------------------------------------------------------------- rotas públicas
@pytest.mark.parametrize('route', ['/auth/login', '/auth/register'])
def test_public_route_rejects_oversized_content_length(monkeypatch, route):
    from app.core import security
    monkeypatch.setattr(security, 'hash_password', lambda *a: pytest.fail('corpo gigante chegou ao hash'))
    monkeypatch.setattr(security, 'verify_password', lambda *a: pytest.fail('corpo gigante chegou ao hash'))
    before = user_count()
    body = json.dumps({**registration(), 'blob': SECRET + 'x' * DEFAULT_MAX_BODY_BYTES})
    response = Api().c.post(route, content=body, headers=JSON_HEADERS)
    assert_413(response)
    assert user_count() == before


@pytest.mark.parametrize('route', ['/auth/login', '/auth/register'])
def test_public_route_rejects_oversized_streaming_body(monkeypatch, route):
    from app.core import security
    monkeypatch.setattr(security, 'hash_password', lambda *a: pytest.fail('corpo gigante chegou ao hash'))
    monkeypatch.setattr(security, 'verify_password', lambda *a: pytest.fail('corpo gigante chegou ao hash'))
    before = user_count()

    def chunks():  # sem Content-Length: o cliente envia em partes (chunked)
        yield b'{"blob":"' + SECRET.encode()
        for _ in range(8):
            yield b'x' * 20000

    response = Api().c.post(route, content=chunks(), headers=JSON_HEADERS)
    assert_413(response)
    assert user_count() == before


@pytest.mark.parametrize('route', ['/auth/password/forgot', '/auth/password/reset'])
def test_other_public_routes_are_also_limited(route):
    assert_413(Api().c.post(route, content=b'{"x":"' + b'y' * DEFAULT_MAX_BODY_BYTES + b'"}', headers=JSON_HEADERS))


def test_normal_requests_still_work_end_to_end():
    api = Api()
    assert api.post('/auth/register', json=registration()).status_code == 201
    assert Api().post('/auth/login', json={'email': 'limite@example.test', 'password': 'Abcdef123!'}).status_code == 200
    # Corpo grande porém abaixo do teto (ex.: 16 KiB de senha inválida) continua chegando à validação.
    big = Api().post('/auth/login', json={'email': 'limite@example.test', 'password': 'x' * 16384})
    assert big.status_code == 422


def test_authenticated_route_body_just_under_and_over_the_limit():
    api = login(make_user())
    pad_under = 'x' * 1000
    ok = api.post('/support/tickets', json={'subject': 'Assunto', 'category': 'tecnico', 'message': 'Mensagem de teste.',
                                            'technical_context': {'nota': pad_under}})
    assert ok.status_code != 413
    over = api.c.post('/support/tickets', content=json.dumps({'subject': 'x', 'blob': 'y' * DEFAULT_MAX_BODY_BYTES}),
                      headers=api._h(JSON_HEADERS))
    assert_413(over)


# ----------------------------------------------------------------------------- avatar
def test_avatar_upload_above_default_limit_still_works(tmp_path, monkeypatch):
    monkeypatch.setattr(me, 'MEDIA_DIR', tmp_path)
    api = login(make_user())
    png = noise_png()
    assert len(png) > DEFAULT_MAX_BODY_BYTES
    response = api.c.post('/me/avatar', files={'file': ('a.png', png, 'image/png')}, headers=api._h())
    assert response.status_code == 200, response.text
    assert response.json()['avatar_url'].startswith('/api/media/avatars/')
    assert len(list((tmp_path / 'avatars').iterdir())) == 1


def test_avatar_between_2mib_and_its_ceiling_gets_the_route_error_and_above_gets_413(tmp_path, monkeypatch):
    monkeypatch.setattr(me, 'MEDIA_DIR', tmp_path)
    api = login(make_user())
    slightly_big = api.c.post('/me/avatar', files={'file': ('a.png', b'0' * (2 * MIB + 10), 'image/png')}, headers=api._h())
    assert slightly_big.status_code == 400 and slightly_big.json()['code'] == 'file_too_large'
    way_big = api.c.post('/me/avatar', files={'file': ('a.png', b'0' * (2 * MIB + MULTIPART_OVERHEAD + 10), 'image/png')},
                         headers=api._h())
    assert_413(way_big)
    assert not (tmp_path / 'avatars').exists() or not list((tmp_path / 'avatars').iterdir())


# ----------------------------------------------------------------------------- anexo de suporte
def test_support_attachment_above_default_limit_works_and_above_ceiling_is_413(tmp_path, monkeypatch):
    monkeypatch.setattr(support_attachments.settings, 'support_attachments_dir', str(tmp_path))
    api = login(make_user('anexo_corpo'))
    ticket = api.post('/support/tickets', json={'subject': 'Erro na imagem', 'category': 'tecnico',
                                                'message': 'Segue o print do problema.'})
    assert ticket.status_code == 201
    url = f"/support/tickets/{ticket.json()['id']}/attachments"
    png = noise_png()
    assert len(png) > DEFAULT_MAX_BODY_BYTES
    ok = api.c.post(url, files={'file': ('a.png', png, 'image/png')}, headers=api._h())
    assert ok.status_code == 201, ok.text
    too_big_for_route = api.c.post(url, files={'file': ('b.png', b'0' * (MIB + 10), 'image/png')}, headers=api._h())
    assert too_big_for_route.status_code == 400  # erro da própria rota, não do middleware
    above_ceiling = api.c.post(url, files={'file': ('c.png', b'0' * (MIB + MULTIPART_OVERHEAD + 10), 'image/png')},
                               headers=api._h())
    assert_413(above_ceiling)


# ----------------------------------------------------------------------------- webhook MP (teto próprio)
def test_mercadopago_webhook_keeps_its_own_413_contract():
    response = Api().c.post('/webhooks/mercadopago', content=b' ' * (64 * KIB + 1))
    assert response.status_code == 413
    assert response.json()['code'] == 'payload_too_large'


# ----------------------------------------------------------------------------- exceções de administração
def test_launch_script_images_payload_passes_but_oversized_one_is_413():
    api, _ = admin_api()
    url = f'/admin/consoles/{uuid.uuid4()}/launch-scripts/{uuid.uuid4()}'
    three_mb = {'steps': [], 'images': {'ref': {'png': 'A' * 3_200_000, 'width': 1920}}}
    response = api.put(url, json=three_mb)
    assert response.status_code != 413  # passou pelo middleware; a rota decide (404/422)
    huge = api.c.put(url, content=json.dumps({'steps': [], 'blob': 'A' * (4 * MIB + 10)}),
                     headers=api._h(JSON_HEADERS))
    assert_413(huge)


def test_notification_template_with_max_utf8_content_passes():
    api, _ = admin_api()
    with tx() as conn:
        tid = one(conn, 'select id from notification_templates limit 1')['id']
    body = {'subject': 'Assunto', 'body_text': 'ç' * 10000, 'body_html': 'ç' * 20000, 'active': True}
    assert len(json.dumps(body)) > DEFAULT_MAX_BODY_BYTES  # JSON escapado passa de 64 KiB
    response = api.put(f'/admin/notification-templates/{tid}', json=body)
    assert response.status_code == 200, response.text
