"""Card 667: termos do streamer e do proprietário só para quem tem o papel, logado."""
import pytest
from psycopg.types.json import Jsonb

from app.core.db import all_, one, tx

from conftest import Api, admin_api, enrollment_payload, login, make_user
from test_card597_streamer_s1 import _accept, _linked

BODY = 'Abertura.\n\n## 1. Repasse\nTexto da versão {version}: liberado 7 dias após a aprovação do pagamento.\n'



@pytest.fixture(autouse=True)
def _keep_terms():
    """`policy_documents` não é limpa entre testes."""
    with tx() as conn:
        current = [r['id'] for r in all_(conn, 'select id from policy_documents where is_current')]
    yield
    with tx() as conn:
        new = "select id from policy_documents where version like '9.%%'"
        conn.execute(f'delete from policy_acceptances where policy_id in ({new})')
        conn.execute("delete from policy_documents where version like '9.%%'")
        conn.execute('update policy_documents set is_current=true, scheduled_for=null where id = any(%s)', (current,))


@pytest.fixture
def boss(world):
    api, _ = admin_api('super667')
    with tx() as conn:          # publicar exige os dados do fornecedor
        for key, value in (('company_legal_name', 'Time de Fora Ltda'), ('company_document', '11.222.333/0001-81'),
                           ('company_address', 'Rua A, 1, Fortaleza'), ('support_email', 'suporte@exemplo.com')):
            conn.execute('''insert into global_settings(key, value) values (%s, %s)
                            on conflict (key) do update set value=excluded.value''', (key, Jsonb(value)))
    return api


def _publish(boss, kind, version):
    r = boss.post('/admin/policies', json={
        'kind': kind, 'version': version, 'title': f'Termo {version}', 'body': BODY.replace('{version}', version),
        'publish': True, 'change_summary': f'Mudança da {version}',
        **({'immediate': True, 'reason': 'Teste do card 667'} if kind == 'streamer_terms' else {})})
    assert r.status_code == 201, r.text


def _enroll(api):
    policy = api.get('/owner/program-terms').json()
    r = api.post('/owner/self-enroll', json=enrollment_payload(policy))
    assert r.status_code == 200, r.text


def _owner(username):
    api = login(make_user(username))
    _enroll(api)
    return api


def _streamer(boss, username):
    _, user, api = _linked(boss, username)
    return user, api


@pytest.mark.parametrize('kind', ['owner_terms', 'streamer_terms'])
def test_historico_publico_nao_entrega_os_termos_de_papel(world, kind):
    visitor = Api()
    assert visitor.get(f'/policies/{kind}/versions').status_code == 404
    with tx() as conn:
        version = one(conn, 'select version from policy_documents where kind=%s and is_current', (kind,))['version']
    assert visitor.get(f'/policies/{kind}/versions/{version}').status_code == 404


def test_termo_do_proprietario_nao_tem_rota_publica(world):
    assert Api().get('/policies/owner_terms').status_code == 404


def test_documentos_gerais_continuam_publicos(world):
    visitor = Api()
    for kind in ('terms', 'privacy', 'cancellation'):
        assert visitor.get(f'/policies/{kind}').status_code == 200, kind
        assert visitor.get(f'/policies/{kind}/versions').status_code == 200, kind


def test_acesso_sem_login_e_negado(world):
    visitor = Api()
    for role in ('owner', 'streamer'):
        assert visitor.get(f'/role-terms/{role}').status_code == 401
        assert visitor.get(f'/role-terms/{role}/versions/1.0').status_code == 401


def test_papel_errado_e_negado(boss):
    player = login(make_user('jogador667'))
    owner = _owner('dono667')
    _, streamer = _streamer(boss, 'stream667')
    for api, role in ((player, 'owner'), (player, 'streamer'), (owner, 'streamer'), (streamer, 'owner'), (boss, 'owner'),
                      (boss, 'streamer')):
        assert api.get(f'/role-terms/{role}').status_code == 403, role
        assert api.get(f'/role-terms/{role}/versions/1.0').status_code == 403, role
    assert owner.get('/role-terms/owner').status_code == 200
    assert streamer.get('/role-terms/streamer').status_code == 200
    assert owner.get('/role-terms/outro').status_code == 422


def test_termo_continua_legivel_com_aceite_pendente(boss):
    _, api = _streamer(boss, 'pendente667')
    data = api.get('/role-terms/streamer').json()
    assert data['accepted_at'] is None and data['body'] and data['version'] and data['history'] == []


def test_so_versoes_aceitas_e_a_vigente_com_a_data_do_aceite(boss):
    _publish(boss, 'streamer_terms', '9.1')
    _, api = _streamer(boss, 'versoes667')
    assert _accept(api).status_code == 200
    _publish(boss, 'streamer_terms', '9.2')       # publicada, nunca aceita por esta pessoa
    _publish(boss, 'streamer_terms', '9.3')
    data = api.get('/role-terms/streamer').json()
    assert data['version'] == '9.3' and data['accepted_at'] is None and data['changes'] == ['Mudança da 9.3']
    assert [v['version'] for v in data['history']] == ['9.1']
    assert data['history'][0]['accepted_at'] and data['history'][0]['valid_until']
    old = api.get('/role-terms/streamer/versions/9.1').json()
    assert old['is_current'] is False and 'versão 9.1' in old['body'] and old['accepted_at']
    assert api.get('/role-terms/streamer/versions/9.2').status_code == 404
    assert api.get('/role-terms/streamer/versions/9.3').json()['is_current'] is True

    assert _accept(api).status_code == 200
    assert api.get('/role-terms/streamer').json()['accepted_at']


def test_aceite_de_outra_pessoa_nao_abre_versao(boss):
    _publish(boss, 'streamer_terms', '9.1')
    _, first = _streamer(boss, 'primeiro667')
    assert _accept(first).status_code == 200
    _publish(boss, 'streamer_terms', '9.2')
    _, second = _streamer(boss, 'segundo667')
    assert second.get('/role-terms/streamer').json()['history'] == []
    assert second.get('/role-terms/streamer/versions/9.1').status_code == 404


def test_perfil_duplo_tem_os_dois_e_a_pendencia_e_por_papel(boss):
    user, api = _streamer(boss, 'duplo667')
    _enroll(api)
    assert _accept(api).status_code == 200
    _publish(boss, 'owner_terms', '9.4')
    owner = api.get('/role-terms/owner').json()
    assert owner['version'] == '9.4' and owner['accepted_at'] is None and len(owner['history']) == 1
    assert api.get('/role-terms/streamer').json()['accepted_at']
    assert api.get('/streamer/summary').status_code == 200        # a pendência de proprietário não fecha o streamer


def test_versao_aceita_sem_texto_guardado_continua_no_historico(boss):
    _publish(boss, 'streamer_terms', '9.1')
    user, api = _streamer(boss, 'semtexto667')
    _publish(boss, 'streamer_terms', '9.2')
    with tx() as conn:          # aceite antigo: sem cópia do texto no registro nem no documento
        conn.execute("""insert into policy_acceptances(user_id, policy_id, context)
            select %s, id, 'streamer_enrollment' from policy_documents where kind='streamer_terms' and version='9.1'""",
                     (user['id'],))
        conn.execute("update policy_documents set archived_body=null where kind='streamer_terms' and version='9.1'")
    history = api.get('/role-terms/streamer').json()['history']
    assert [(v['version'], v['has_text']) for v in history] == [('9.1', False)]
    assert api.get('/role-terms/streamer/versions/9.1').status_code == 404
