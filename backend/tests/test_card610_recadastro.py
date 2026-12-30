"""Card 610: depois da exclusão de uma conta, nome público e vínculo Google ficam livres para recadastro."""
from urllib.parse import parse_qs, urlparse

from app.core import timeutil
from app.core.db import all_, one, tx
from app.services import google_oauth
from conftest import Api, admin_api, make_user

SUB = 'card610-sub'
EMAIL = 'card610@example.com'


def _mock_google(monkeypatch, *, sub=SUB, email=EMAIL):
    monkeypatch.setattr(google_oauth.settings, 'google_client_id', 'test')
    monkeypatch.setattr(google_oauth.settings, 'google_client_secret', 'test')

    class Response:
        def __init__(self, data):
            self.data = data

        def raise_for_status(self):
            pass

        def json(self):
            return self.data

    monkeypatch.setattr(google_oauth.httpx, 'post', lambda *a, **k: Response({'access_token': 'test'}))
    monkeypatch.setattr(google_oauth.httpx, 'get', lambda *a, **k: Response(
        {'sub': sub, 'email': email, 'email_verified': True, 'name': 'Jogador Google'}))


def _google_callback():
    api = Api()
    start = api.get('/auth/google/start?intent=login', follow_redirects=False)
    state = parse_qs(urlparse(start.headers['location']).query)['state'][0]
    return api.get(f'/auth/google/callback?code=x&state={state}', follow_redirects=False)


def _link_google(user_id, sub=SUB):
    with tx() as conn:
        conn.execute("""insert into linked_accounts(user_id,provider,link_type,provider_subject,provider_email)
                        values (%s,'google','oauth',%s,%s)""", (user_id, sub, EMAIL))


def _register(username, email):
    return Api().post('/auth/register', json={
        'full_name': 'Pessoa Nova', 'username': username, 'email': email, 'password': 'SenhaForte123',
        'password_confirm': 'SenhaForte123', 'accept_terms': True, 'accept_privacy': True, 'confirm_adult': True})


def _admin_delete(user):
    admin, _ = admin_api('chefe610')
    r = admin.delete(f"/admin/users/{user['id']}", json={'reason': 'pedido do titular'})
    assert r.status_code == 200, r.text


def _legacy_admin_delete(user_id):
    """Estado deixado pela exclusão administrativa anterior ao card 610."""
    with tx() as conn:
        conn.execute("update users set deleted_at=%s, status='suspended', suspended_reason='teste' where id=%s",
                     (timeutil.now(), user_id))


def test_google_reentra_apos_exclusao_pelo_admin(monkeypatch):
    _mock_google(monkeypatch)
    old = make_user('TMA', email=EMAIL)
    _link_google(old['id'])
    _admin_delete(old)

    r = _google_callback()
    assert r.status_code == 302, r.text
    assert r.headers['location'].endswith('/aceite-termos')
    with tx() as conn:
        new = one(conn, 'select id from users where lower(email)=%s and deleted_at is null', (EMAIL,))
        links = all_(conn, 'select user_id, unlinked_at from linked_accounts where provider_subject=%s', (SUB,))
        kept = one(conn, 'select email, full_name, username, deleted_at from users where id=%s', (old['id'],))
        audit = one(conn, "select 1 from audit_logs where action='user.deleted' and record_id=%s", (str(old['id']),))
    assert str(new['id']) != str(old['id'])
    assert sorted(x['unlinked_at'] is None for x in links) == [False, True]
    assert kept['deleted_at'] and kept['email'] == EMAIL and kept['full_name'] == 'Pessoa TMA'
    assert kept['username'].startswith('removido_') and audit


def test_nome_publico_reaproveitado_apos_exclusao_pelo_admin():
    old = make_user('TMA', email=EMAIL)
    _admin_delete(old)
    r = _register('tma', EMAIL)
    assert r.status_code in (200, 201), r.text


def test_google_de_conta_excluida_antes_da_correcao_nao_da_erro_interno(monkeypatch):
    _mock_google(monkeypatch)
    old = make_user('TMA', email=EMAIL)
    _link_google(old['id'])
    _legacy_admin_delete(old['id'])

    r = _google_callback()
    assert r.status_code == 302, r.text
    assert r.headers['location'].endswith('/entrar?erro=google_conta_excluida')
    with tx() as conn:
        assert not one(conn, 'select 1 from users where lower(email)=%s and deleted_at is null', (EMAIL,))


def test_script_simula_por_padrao_e_aplica_uma_vez(monkeypatch):
    from app.release_deleted_identities import release_deleted_identities

    _mock_google(monkeypatch)
    old = make_user('TMA', email=EMAIL)
    _link_google(old['id'])
    _legacy_admin_delete(old['id'])
    other = make_user('outro610')  # linha legada fora de 'suspended' não pode abortar o --apply
    with tx() as conn:
        conn.execute("update users set deleted_at=%s where id=%s", (timeutil.now(), other['id']))
    active = make_user('ativo610')
    _link_google(active['id'], 'outro-sub')

    expected = [{'user_id': str(old['id']), 'username': 'TMA', 'google_links': 1},
                {'user_id': str(other['id']), 'username': 'outro610', 'google_links': 0}]
    by_name = lambda rows: sorted(rows, key=lambda r: r['username'])
    expected = by_name(expected)
    assert by_name(release_deleted_identities()) == expected
    with tx() as conn:
        assert one(conn, 'select username from users where id=%s', (old['id'],))['username'] == 'TMA'
        assert one(conn, 'select 1 from linked_accounts where user_id=%s and unlinked_at is null', (old['id'],))

    assert by_name(release_deleted_identities(apply=True)) == expected
    assert release_deleted_identities(apply=True) == []
    with tx() as conn:
        # O gatilho de linha registra a troca (sem o nome, que é redigido).
        assert one(conn, """select 1 from audit_logs where source='db_trigger' and table_name='users'
                   and record_id=%s and 'username'=any(changed_fields)""", (str(old['id']),))
        assert one(conn, 'select username from users where id=%s', (active['id'],))['username'] == 'ativo610'
        assert one(conn, 'select 1 from linked_accounts where user_id=%s and unlinked_at is null', (active['id'],))

    assert _register('TMA', 'novo610@example.com').status_code in (200, 201)
    assert _google_callback().headers['location'].endswith('/aceite-termos')


def test_google_apos_exclusao_pelo_titular_mostra_mensagem(monkeypatch):
    _mock_google(monkeypatch)
    old = make_user('TMA', email=EMAIL)
    _link_google(old['id'])
    api = Api()
    assert api.post('/auth/login', json={'email': EMAIL, 'password': old['password']}).status_code == 200
    r = api.post('/me/deletion', json={'current_password': old['password'], 'confirmed': True,
                                       'idempotency_key': '00000000-0000-4000-8000-000000000610'})
    assert r.status_code in (200, 202), r.text

    assert _register('TMA', 'outro610@example.com').status_code in (200, 201)
    r = _google_callback()
    assert r.status_code == 302, r.text
    assert r.headers['location'].endswith('/entrar?erro=email_unavailable')
