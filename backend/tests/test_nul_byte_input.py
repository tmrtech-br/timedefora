"""NUL500: byte NUL (\\x00) em JSON, query, path e form deve falhar com 400/422 sem 500 nem eco."""
import base64
import io
import json
from uuid import uuid4

import psycopg
import pytest
from fastapi import Depends, FastAPI, Form
from fastapi.testclient import TestClient
from PIL import Image
from psycopg.types import json as pgjson

from app.core import db
from app.core.errors import AppError
from app.core.json_validation import validate_json_text
from app.core.text_validation import INVALID_TEXT_MESSAGE, validate_text
from app.main import app
from app.routers import me
from app.services import auth, support_attachments
from conftest import Api, admin_api, login, make_user

NUL = 'Privado\x00Texto'


def raw_json(api, method, path, payload, headers=None):
    hdr = {'content-type': 'application/json'}
    if headers:
        hdr.update(headers)
    return api.c.request(method, path, content=json.dumps(payload).encode('ascii'), headers=api._h(hdr))


def rejected(response):
    assert response.status_code in (400, 422), f'{response.status_code}: {response.text}'
    if response.status_code == 422:
        assert response.json()['code'] == 'validation_error'
    assert 'Privado' not in response.text
    assert '\\u0000' not in response.text.lower()
    assert '\x00' not in response.text


def tiny_png() -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', (16, 16), (10, 20, 30)).save(buf, format='PNG')
    data = buf.getvalue()
    assert b'\x00' in data
    return data


@pytest.mark.parametrize('field', ['full_name', 'username', 'email', 'password'])
def test_public_registration_nul_json(field):
    payload = dict(full_name='Pessoa Teste', username='nuluser', email='nul@example.test',
                   password='SenhaForte123!', password_confirm='SenhaForte123!',
                   accept_terms=True, accept_privacy=True)
    payload[field] = NUL
    rejected(raw_json(Api(), 'POST', '/auth/register', payload))


@pytest.mark.parametrize('path,payload', [
    ('/auth/login', {'email': NUL, 'password': 'SenhaForte123!'}),
    ('/auth/login', {'email': 'nul@example.test', 'password': NUL}),
    ('/auth/password/forgot', {'email': NUL}),
])
def test_public_auth_nul_json(path, payload):
    rejected(raw_json(Api(), 'POST', path, payload))


@pytest.mark.parametrize('case', ['register_name', 'register_email', 'login', 'forgot'])
def test_direct_auth_nul_before_side_effects(case, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('Entrada com NUL alcançou rate limit/hash/banco')

    monkeypatch.setattr(auth.security, 'rate_limit', forbidden)
    monkeypatch.setattr(auth.security, 'hash_password', forbidden)
    data = dict(full_name='Pessoa Teste', username='nuluser', email='nul@example.test',
                password='SenhaForte123!', password_confirm='SenhaForte123!',
                accept_terms=True, accept_privacy=True)
    if case.startswith('register'):
        data['full_name' if case == 'register_name' else 'email'] = NUL
        call = lambda: auth.register(data, '127.0.0.1', 'pytest')
    elif case == 'login':
        call = lambda: auth.login(NUL, 'SenhaForte123!', '127.0.0.1', 'pytest')
    else:
        call = lambda: auth.forgot_password(NUL, '127.0.0.1')
    with pytest.raises(AppError) as exc:
        call()
    assert (exc.value.status, exc.value.code) == (422, 'validation_error')
    assert 'Privado' not in exc.value.message


@pytest.mark.parametrize('payload', [
    {'subject': NUL, 'category': 'tecnico', 'message': 'Mensagem valida'},
    {'subject': 'Assunto valido', 'category': 'tecnico', 'message': NUL},
    {'subject': 'Assunto valido', 'category': 'tecnico', 'message': 'Mensagem valida',
     'technical_context': {'nota': NUL}},
])
def test_support_ticket_nul_json(payload):
    api = login(make_user('nul_sup'))
    rejected(raw_json(api, 'POST', '/support/tickets', payload))


def test_authenticated_json_dict_and_launch_scripts():
    api = login(make_user('nul_bind'))
    rejected(raw_json(api, 'PUT', '/me/input-bindings', {'keys': {NUL: 'CROSS'}}))
    admin, _ = admin_api()
    with db.tx() as conn:
        game = db.insert(conn, 'games', {'slug': 'nul-game', 'title': 'Original'})
    rejected(raw_json(admin, 'PATCH', f"/admin/games/{game['id']}", {'title': NUL}))
    with db.tx() as conn:
        assert db.one(conn, 'select title from games where id=%s', (game['id'],))['title'] == 'Original'
    ls_path = f'/admin/consoles/{uuid4()}/launch-scripts/{uuid4()}'
    for payload in ({'steps': [NUL]}, {'steps': [], 'images': {NUL: {'png': 'A'}}},
                    {'steps': [], 'images': {'ref': {'png': NUL}}}):
        rejected(raw_json(admin, 'PUT', ls_path, payload))


def test_query_params_nul():
    rejected(Api().c.get('/catalog/games', params={'q': NUL}))
    rejected(Api().c.get('/catalog/games?q=Privado%00Texto'))
    rejected(Api().c.get('/catalog/games', params={NUL: '1'}))
    user_api = login(make_user('nul_q'))
    rejected(user_api.c.get('/games/title-suggestions', params={'q': NUL}))
    rejected(user_api.c.get('/me/payments', params={'q': NUL}))
    admin, _ = admin_api()
    rejected(admin.c.get('/admin/reservations', params={'q': NUL}))


def test_path_params_nul_and_unmatched_404():
    rejected(Api().c.get('/catalog/games/Privado%00Texto'))
    admin, _ = admin_api()
    rejected(admin.c.get('/admin/games/Privado%00Texto'))
    assert Api().c.get('/rota-inexistente%00').status_code == 404
    assert Api().c.get('/media/avatars/Privado%00Texto.png').status_code == 404


def test_form_nul_rejected_and_valid_uploads_preserved(tmp_path, monkeypatch):
    monkeypatch.setattr(me, 'MEDIA_DIR', tmp_path / 'media')
    monkeypatch.setattr(support_attachments.settings, 'support_attachments_dir', str(tmp_path / 'att'))
    png = tiny_png()
    api = login(make_user('nul_up'))

    # Uploads binarios validos (contem bytes \x00 no PNG) continuam funcionando.
    avatar_ok = api.c.post('/me/avatar', files={'file': ('avatar.png', png, 'image/png')}, headers=api._h())
    assert avatar_ok.status_code == 200, avatar_ok.text

    ticket = api.post('/support/tickets', json={'subject': 'Erro imagem', 'category': 'tecnico',
                                                'message': 'Print em anexo.'})
    assert ticket.status_code == 201
    att_url = f"/support/tickets/{ticket.json()['id']}/attachments"
    att_ok = api.c.post(att_url, files={'file': ('print.png', png, 'image/png')}, headers=api._h())
    assert att_ok.status_code == 201, att_ok.text

    # NUL literal em filename ou campos de texto multipart deve ser rejeitado.
    boundary = '----nulboundary'
    raw_mp = (
        f'--{boundary}\r\n'
        f'Content-Disposition: form-data; name="file"; filename="{NUL}.png"\r\n'
        f'Content-Type: image/png\r\n\r\n'
    ).encode('utf-8') + png + f'\r\n--{boundary}--\r\n'.encode('utf-8')
    rejected(api.c.post('/me/avatar', content=raw_mp,
                        headers=api._h({'content-type': f'multipart/form-data; boundary={boundary}'})))
    rejected(api.c.post(att_url, files={'file': ('print.png', png, 'image/png')},
                        data={'message_id': NUL}, headers=api._h()))
    rejected(api.c.post(att_url, files={'file': ('print.png', png, 'image/png')},
                        data={'extra': NUL}, headers=api._h()))
    rejected(Api().c.post('/auth/login', data={'email': NUL, 'password': 'x'}))


def test_isolated_form_text_validation():
    isolated = FastAPI(dependencies=[Depends(validate_json_text)], exception_handlers=app.exception_handlers)

    @isolated.post('/form')
    def submit(note: str = Form(...)):
        return {'note': note}

    client = TestClient(isolated)
    rejected(client.post('/form', data={'note': NUL}))
    ok = client.post('/form', data={'note': 'Texto válido 😀'})
    assert ok.status_code == 200
    assert ok.json() == {'note': 'Texto válido 😀'}


def test_valid_launch_script_payload_still_passes_validation():
    admin, _ = admin_api()
    png_b64 = base64.b64encode(tiny_png()).decode('ascii')
    url = f'/admin/consoles/{uuid4()}/launch-scripts/{uuid4()}'
    response = admin.put(url, json={'steps': ['wait:1'], 'images': {'ref': {'png': png_b64, 'width': 1920}}})
    assert response.status_code == 404  # passou pela validacao de entrada e do roteiro; console inexistente


@pytest.mark.parametrize('operation', ['one', 'all_', 'insert', 'update', 'update_empty', 'raw_exec', 'raw_jsonb'])
def test_sql_parameters_and_direct_execute_rollback(operation):
    with pytest.raises(AppError) as exc:
        with db.tx() as conn:
            db.insert(conn, 'games', {'slug': 'nul-rollback', 'title': 'Original'})
            if operation in ('one', 'all_'):
                getattr(db, operation)(conn, 'select %s::text', (NUL,))
            elif operation == 'insert':
                db.insert(conn, 'games', {'slug': 'bad', 'title': NUL})
            elif operation == 'update':
                db.update(conn, 'games', uuid4(), {'title': NUL})
            elif operation == 'update_empty':
                db.update(conn, 'games', NUL, {})
            elif operation == 'raw_exec':
                conn.execute('select %s::text', (NUL,)).fetchone()
            else:
                conn.execute('select %s::jsonb', (pgjson.Jsonb({'k': NUL}),)).fetchone()
    assert exc.value.status == 422
    assert exc.value.code == 'validation_error'
    with db.tx() as conn:
        assert db.one(conn, "select id from games where slug='nul-rollback'") is None


def test_validate_text_rejects_nul_variants():
    for value in (NUL, {NUL: 'ok'}, {'nested': [1, (NUL,)]}):
        with pytest.raises(AppError) as exc:
            validate_text(value)
        assert (exc.value.status, exc.value.code, exc.value.message) == (422, 'validation_error', INVALID_TEXT_MESSAGE)


def test_data_error_handler_only_catches_invalid_text_and_never_echoes(caplog):
    isolated = FastAPI(exception_handlers=app.exception_handlers)

    @isolated.post('/nul-db')
    def nul_db():
        with db.get_pool().connection() as conn:
            return conn.execute('select %s::text', (NUL,)).fetchone()

    @isolated.post('/jsonb-nul')
    def jsonb_nul():
        with db.get_pool().connection() as conn:
            return conn.execute('select %s::jsonb', (pgjson.Jsonb({'secret': NUL}),)).fetchone()

    @isolated.post('/div-zero')
    def div_zero():
        with db.get_pool().connection() as conn:
            return conn.execute('select 1/0').fetchone()

    client = TestClient(isolated, raise_server_exceptions=False)
    for path in ('/nul-db', '/jsonb-nul'):
        rejected(client.post(path))
    assert 'Privado' not in caplog.text
    assert '\\u0000' not in caplog.text.lower()
    assert client.post('/div-zero').status_code == 500


def test_x_request_id_with_nul_does_not_500():
    response = Api().c.get('/catalog/home', headers={'x-request-id': f'req{NUL}'})
    assert response.status_code == 200
    assert '\x00' not in response.headers.get('x-request-id', '')


def test_webhook_nul_preserves_rejection_quota_and_logout_ignored_body():
    wh = raw_json(Api(), 'POST', '/webhooks/mercadopago', {'action': NUL})
    assert wh.status_code == 401
    assert wh.json()['code'] == 'invalid_signature'
    with db.tx() as conn:
        assert db.one(conn, "select count(*) n from rate_limit_buckets where bucket_key like 'mp-webhook:%'")['n'] == 1

    logout = Api().c.post('/auth/logout', content=b'{"text":"\\u0000"}', headers={'content-type': 'application/json'})
    assert logout.status_code == 200
