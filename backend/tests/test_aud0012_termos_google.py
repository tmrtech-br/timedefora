"""AUD-0012: aceite de termos e privacidade para contas criadas via Google OAuth."""
from urllib.parse import parse_qs, urlparse

from app.core.db import all_, insert, tx
from app.services import google_oauth
from conftest import at, login, make_user, reserve


def _make_google_user(username: str = 'google_user'):
    user = make_user(username)
    api = login(user)
    with tx() as conn:
        conn.execute('update users set password_hash=null where id=%s', (user['id'],))
        insert(conn, 'linked_accounts', {
            'user_id': user['id'],
            'provider': 'google',
            'link_type': 'oauth',
            'provider_subject': f'sub-{username}',
            'provider_email': user['email'],
            'display_name': user['full_name'],
        })
    return user, api


def test_usuario_google_sem_senha_termos_pendentes_e_aceite(world, freeze):
    freeze(at(2, 8))
    user, api = _make_google_user('google_novo')

    me = api.get('/me').json()
    assert me['terms_pending'] is True
    assert api.get('/me/session').json()['user']['terms_pending'] is True

    # Criação de reserva fica bloqueada até aceitar termos e privacidade.
    blocked = reserve(api, world, 10)
    assert blocked.status_code == 403
    assert blocked.json()['code'] == 'terms_required'
    assert blocked.json()['detail'] == 'Aceite os Termos de Uso e a Política de Privacidade para continuar.'

    # Validação: accept_terms, accept_privacy e confirm_adult precisam ser True.
    assert api.post('/me/accept-terms', json={'accept_terms': True, 'accept_privacy': False, 'confirm_adult': True}).status_code == 422
    assert api.post('/me/accept-terms', json={'accept_terms': False, 'accept_privacy': True, 'confirm_adult': True}).status_code == 422
    assert api.post('/me/accept-terms', json={'accept_terms': True, 'accept_privacy': True, 'confirm_adult': False}).status_code == 422
    assert api.post('/me/accept-terms', json={}).status_code == 422

    # Aceite completo libera a conta e grava policy_acceptances com context='signup'.
    ok = api.post('/me/accept-terms', json={'accept_terms': True, 'accept_privacy': True, 'confirm_adult': True})
    assert ok.status_code == 200, ok.text
    assert ok.json()['terms_pending'] is False
    assert api.get('/me').json()['terms_pending'] is False

    with tx() as conn:
        rows = all_(
            conn,
            """select pa.context, pa.ip, pd.kind
               from policy_acceptances pa
               join policy_documents pd on pd.id=pa.policy_id
               where pa.user_id=%s
               order by pd.kind""",
            (user['id'],),
        )
    assert [r['kind'] for r in rows] == ['privacy', 'terms']
    assert all(r['context'] == 'signup' for r in rows)
    assert all(r['ip'] for r in rows)

    # Idempotente: chamar novamente retorna 200 sem duplicar registros.
    again = api.post('/me/accept-terms', json={'accept_terms': True, 'accept_privacy': True, 'confirm_adult': True})
    assert again.status_code == 200
    with tx() as conn:
        count = conn.execute('select count(*) n from policy_acceptances where user_id=%s', (user['id'],)).fetchone()['n']
    assert count == 2

    # Após o aceite, a reserva volta a ser permitida.
    allowed = reserve(api, world, 10)
    assert allowed.status_code == 201, allowed.text


def test_usuario_normal_com_senha_nao_fica_pendente(world, freeze):
    freeze(at(2, 8))
    user = make_user('usuario_senha')
    api = login(user)

    assert api.get('/me').json()['terms_pending'] is False
    assert reserve(api, world, 10).status_code == 201

    # Mesmo vinculando Google depois, conta com senha nunca fica pendente.
    with tx() as conn:
        insert(conn, 'linked_accounts', {
            'user_id': user['id'],
            'provider': 'google',
            'link_type': 'oauth',
            'provider_subject': 'sub-usuario-senha',
            'provider_email': user['email'],
            'display_name': user['full_name'],
        })
    assert api.get('/me').json()['terms_pending'] is False


def test_google_callback_redireciona_usuario_novo_para_aceite_termos(monkeypatch):
    monkeypatch.setattr(google_oauth.settings, 'google_client_id', 'test-client-id')
    monkeypatch.setattr(google_oauth.settings, 'google_client_secret', 'test-client-secret')

    class _FakeResp:
        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self._payload

    monkeypatch.setattr(google_oauth.httpx, 'post', lambda *a, **kw: _FakeResp({'access_token': 'tok-1'}))
    monkeypatch.setattr(
        google_oauth.httpx,
        'get',
        lambda *a, **kw: _FakeResp({
            'sub': 'google-sub-novo-1',
            'email': 'novogoogle@teste.com',
            'email_verified': True,
            'name': 'Novo Google',
            'given_name': 'Novo',
        }),
    )

    state_new = parse_qs(urlparse(google_oauth.start('login', None)).query)['state'][0]
    res_new = google_oauth.callback('code-1', state_new, '127.0.0.1', 'pytest')
    assert res_new['redirect'] == '/aceite-termos'
    assert res_new.get('session_token')

    state_existing = parse_qs(urlparse(google_oauth.start('login', None)).query)['state'][0]
    res_existing = google_oauth.callback('code-2', state_existing, '127.0.0.1', 'pytest')
    assert res_existing['redirect'] == '/'
    assert res_existing.get('session_token')
