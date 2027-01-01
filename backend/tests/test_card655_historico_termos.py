"""Card 655: histórico público das versões (migração 152) e "o que mudou" no novo aceite."""
import pytest
from psycopg.types.json import Jsonb

from app.core.db import all_, one, tx
from app.services import legal
from conftest import Api, accept_payload, admin_api, at, login, make_user

BODY = '## Regras\nTexto da versão {version} com aviso de {tempo_pagamento} minutos.'


@pytest.fixture(autouse=True)
def _restore_policies():
    """policy_documents não é limpa entre testes: desfaz as versões publicadas aqui."""
    with tx() as conn:
        current = [r['id'] for r in all_(conn, 'select id from policy_documents where is_current')]
    yield
    with tx() as conn:
        conn.execute("""delete from policy_acceptances where policy_id in
                        (select id from policy_documents where version like '9.%%')""")
        conn.execute("delete from policy_documents where version like '9.%%'")
        conn.execute('update policy_documents set is_current=true where id = any(%s)', (current,))


@pytest.fixture(autouse=True)
def _supplier(world):
    with tx() as conn:          # publicar exige os dados do fornecedor
        for key, value in (('company_legal_name', 'Time de Fora Ltda'), ('company_document', '11.222.333/0001-81'),
                           ('company_address', 'Rua A, 1, Fortaleza'), ('support_email', 'suporte@exemplo.com')):
            conn.execute('''insert into global_settings(key, value) values (%s, %s)
                            on conflict (key) do update set value=excluded.value''', (key, Jsonb(value)))


def _publish(admin, version, changes='', kind='terms'):
    r = admin.post('/admin/policies', json={'kind': kind, 'version': version, 'title': 'Termos de Uso',
                                            'body': BODY.replace('{version}', version), 'change_summary': changes})
    assert r.status_code == 201, r.text


def test_historico_publico_guarda_o_texto_e_o_periodo_de_cada_versao(world, freeze):
    freeze(at(2, 8, year=2027, month=2))
    admin, _ = admin_api('arquivo655')
    _publish(admin, '9.1', '- Primeira oficial')
    freeze(at(5, 8, year=2027, month=2))
    _publish(admin, '9.2', 'Aviso de 30 dias\n\n- Cita a Stripe')

    visitor = Api()
    versions = visitor.get('/policies/terms/versions').json()
    assert [(v['version'], v['is_current']) for v in versions[:2]] == [('9.2', True), ('9.1', False)]
    assert versions[0]['changes'] == ['Aviso de 30 dias', 'Cita a Stripe'] and versions[0]['valid_until'] is None
    assert versions[1]['valid_from'] < versions[1]['valid_until'] == versions[0]['valid_from']

    with tx() as conn:   # mudar o parâmetro depois não reescreve o texto antigo
        old_minutes = one(conn, "select body from policy_documents where version='9.1' and kind='terms'")
        assert '{tempo_pagamento}' in old_minutes['body']
        conn.execute("""insert into global_settings(key, value) values ('hold_minutes', '77')
                        on conflict (key) do update set value=excluded.value""")
    old = visitor.get('/policies/terms/versions/9.1').json()
    assert old['is_current'] is False and 'versão 9.1' in old['body']
    assert '{tempo_pagamento}' not in old['body'] and '77 minutos' not in old['body']
    assert '77 minutos' in visitor.get('/policies/terms/versions/9.2').json()['body']


def test_rascunho_versao_inexistente_e_tipo_desconhecido_nao_aparecem(world, freeze):
    freeze(at(2, 8, year=2027, month=2))
    admin, _ = admin_api('rascunho655')
    draft = admin.post('/admin/policies', json={'kind': 'terms', 'version': '9.3', 'title': 'Termos de Uso',
                                                'body': BODY, 'publish': False})
    assert draft.status_code == 201, draft.text
    visitor = Api()
    assert '9.3' not in [v['version'] for v in visitor.get('/policies/terms/versions').json()]
    assert visitor.get('/policies/terms/versions/9.3').status_code == 404
    assert visitor.get('/policies/outro/versions').status_code == 404
    for kind in ('privacy', 'cancellation'):
        assert visitor.get(f'/policies/{kind}/versions').status_code == 200, kind
    for kind in ('owner_terms', 'streamer_terms'):   # card 667: só para quem tem o papel, logado
        assert visitor.get(f'/policies/{kind}/versions').status_code == 404, kind


def test_rascunho_publicado_leva_o_resumo_e_vai_para_o_arquivo(world, freeze):
    freeze(at(2, 8, year=2027, month=2))
    admin, _ = admin_api('publica655')
    draft = admin.post('/admin/policies', json={'kind': 'privacy', 'version': '9.4', 'title': 'Privacidade',
                                                'body': BODY.replace('{version}', '9.4'), 'publish': False, 'change_summary': 'Envio à Stripe'}).json()
    assert admin.post(f"/admin/policies/{draft['id']}/publish", json={}).status_code == 200
    first = Api().get('/policies/privacy/versions').json()[0]
    assert first['version'] == '9.4' and first['changes'] == ['Envio à Stripe']
    with tx() as conn:
        assert one(conn, "select archived_body from policy_documents where id=%s", (draft['id'],))['archived_body']


def test_so_quem_ja_tinha_aceitado_ve_o_que_mudou(world, freeze):
    freeze(at(2, 8, year=2027, month=2))
    old_user, new_user = login(make_user('antigo655')), login(make_user('novato655', accept_terms=False))
    admin, _ = admin_api('mudou655b')
    _publish(admin, '9.5', 'Cancelando com menos de 2 horas, você recebe 50%')
    me = old_user.get('/me').json()
    assert me['terms_update'] is True and me['terms_changes'] == ['Cancelando com menos de 2 horas, você recebe 50%']
    first = new_user.get('/me').json()
    assert first['terms_pending'] is True and first['terms_update'] is False and first['terms_changes'] == []
    assert old_user.post('/me/accept-terms', json=accept_payload(old_user)).status_code == 200
    assert old_user.get('/me').json()['terms_changes'] == []


def test_sem_a_migracao_o_resumo_e_recusado_e_o_historico_mostra_a_vigente(world, freeze, monkeypatch):
    freeze(at(2, 8, year=2027, month=2))
    admin, _ = admin_api('semmig655')
    real = legal.has_column
    monkeypatch.setattr(legal, 'has_column', lambda conn, table, column:
                        False if column in ('change_summary', 'archived_body') else real(conn, table, column))
    refused = admin.post('/admin/policies', json={'kind': 'terms', 'version': '9.6', 'title': 'Termos de Uso',
                                                  'body': BODY.replace('{version}', '9.6'), 'change_summary': 'algo'})
    assert refused.status_code == 409 and refused.json()['code'] == 'migration_pending'
    _publish(admin, '9.7')
    assert Api().get('/policies/terms/versions').json()[0]['version'] == '9.7'


def test_falta_so_a_maioridade_nao_conta_como_termos_novos(world, freeze):
    user = make_user('maior655')
    api = login(user)
    with tx() as conn:
        conn.execute('update users set adult_confirmed_at=null where id=%s', (user['id'],))
    me = api.get('/me').json()
    assert me['terms_pending'] is True and me['terms_update'] is False

