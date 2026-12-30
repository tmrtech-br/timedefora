"""Card 604: versão nova dos Termos do Streamer é agendada; o novo aceite só é exigido a partir da data."""
from datetime import timedelta

import pytest
from psycopg.types.json import Jsonb

from app.core import timeutil
from app.core.db import all_, one, tx
from app.services import streamer_link, streamer_retention, streamer_terms

from conftest import admin_api, at, login
from test_card597_streamer_s1 import _accept, _linked

NOW = at(2, 7, 0)
BODY = 'Abertura nova.\n\n## 1. Retenção\n{retencao_streamer}\n'


@pytest.fixture(autouse=True)
def _keep_terms():
    """`policy_documents` não é limpa entre testes."""
    with tx() as conn:
        current = one(conn, "select id from policy_documents where kind='streamer_terms' and is_current")['id']
        known = [r['id'] for r in all_(conn, "select id from policy_documents where kind='streamer_terms'")]
    yield
    with tx() as conn:
        new = "select id from policy_documents where kind='streamer_terms' and not (id = any(%s))"
        conn.execute(f'delete from policy_acceptances where policy_id in ({new})', (known,))
        conn.execute("delete from policy_documents where kind='streamer_terms' and not (id = any(%s))", (known,))
        conn.execute('''update policy_documents set is_current=true, scheduled_for=null, frozen_retention_days=null
                        where id=%s''', (current,))


@pytest.fixture
def boss(world):
    api, _ = admin_api('super604')
    with tx() as conn:          # publicar exige os dados do fornecedor
        for key, value in (('company_legal_name', 'Time de Fora Ltda'), ('company_document', '11.222.333/0001-81'),
                           ('company_address', 'Rua A, 1, Fortaleza'), ('support_email', 'suporte@exemplo.com')):
            conn.execute('''insert into global_settings(key, value) values (%s, %s)
                            on conflict (key) do update set value=excluded.value''', (key, Jsonb(value)))
    return api


@pytest.fixture
def person(boss):
    _, user, api = _linked(boss, 'vinculado604')
    assert _accept(api).status_code == 200
    return user, api


def _publish(boss, version='9.0', **extra):
    return boss.post('/admin/policies', json={'kind': 'streamer_terms', 'version': version, 'title': 'Termos do Streamer',
                                              'body': BODY, 'publish': True, **extra})


def _set(boss, key, value):
    return boss.put(f'/admin/settings/{key}', json={'value': value, 'reason': 'Decisão do dono'})


def _state(api):
    return api.get('/streamer/access').json()


def _notices(user):
    with tx() as conn:
        return all_(conn, """select * from notification_deliveries where event_code='streamer_terms' and user_id=%s
                             order by channel""", (user['id'],))


def _bell(user):
    with tx() as conn:
        return all_(conn, "select * from notifications where event_code='streamer_terms' and user_id=%s", (user['id'],))


def test_publicar_agenda_em_30_dias_avisa_e_so_exige_aceite_na_data(boss, person, freeze):
    user, api = person
    before = _state(api)['terms']['version']
    r = _publish(boss)
    assert r.status_code == 201, r.text
    assert not r.json()['is_current']
    state = _state(api)
    assert state['terms']['version'] == before and state['terms']['accepted_at']
    assert state['upcoming_terms']['version'] == '9.0' and '{' not in state['upcoming_terms']['body']
    assert api.get('/policies/streamer_terms').json()['version'] == before
    sent = _notices(user)
    assert [d['channel'] for d in sent] == ['email'] and len(_bell(user)) == 1
    overview = boss.get('/admin/policies/streamer-terms').json()
    assert overview['scheduled']['version'] == '9.0' and overview['current']['version'] == before
    assert [n['username'] for n in overview['notified']] == [user['username']] and overview['linked'] == 1

    freeze(NOW + timedelta(days=30, seconds=-1))
    with tx() as conn:
        assert streamer_link.terms_pending(conn, user['id']) is False
    freeze(NOW + timedelta(days=30))
    with tx() as conn:
        assert streamer_link.terms_pending(conn, user['id']) is True
        doc = one(conn, "select * from policy_documents where kind='streamer_terms' and is_current")
    assert doc['version'] == '9.0' and doc['scheduled_for'] is None and doc['published_at'] == NOW + timedelta(days=30)
    assert streamer_terms.promote_due() == 0


def test_versao_agendada_nao_se_aceita_nem_se_edita_antes(boss, person):
    _, api = person
    row = _publish(boss).json()
    terms = _state(api)['terms']
    r = api.post('/streamer/terms/accept', json={'policy_version_id': row['id'], 'text_hash': terms['text_hash'],
                                                 'password': 'SenhaForte123', 'accepted_sections': [0]})
    assert r.status_code == 409 and r.json()['code'] == 'outdated_terms'
    assert boss.put(f"/admin/policies/{row['id']}", json={'title': 'Outro', 'body': BODY}).status_code == 409
    r = boss.post(f"/admin/policies/{row['id']}/publish", json={})
    assert r.status_code == 409 and r.json()['code'] == 'already_scheduled'


def test_prazo_e_parametro_do_superadmin_de_1_a_90(boss, world):
    staff, _ = admin_api('adm604', role='admin')
    assert _set(staff, 'streamer_terms_notice_days', 10).status_code == 403
    for value in (0, 91, '10'):
        assert _set(boss, 'streamer_terms_notice_days', value).status_code == 422, value
    assert _set(boss, 'streamer_terms_notice_days', 10).status_code == 200
    assert _publish(boss).json()['scheduled_for'].startswith((NOW + timedelta(days=10)).date().isoformat())
    assert staff.get('/admin/policies/streamer-terms').status_code == 403
    assert _publish(staff, '9.1', immediate=True, reason='pressa').status_code == 403


def test_vigencia_imediata_exige_motivo_e_antecipa_a_agendada(boss, person):
    user, api = person
    r = _publish(boss, immediate=True)
    assert r.status_code == 422 and r.json()['code'] == 'reason_required'
    row = _publish(boss).json()
    r = boss.post(f"/admin/policies/{row['id']}/publish", json={'immediate': True, 'reason': 'Exigência legal'})
    assert r.status_code == 200, r.text
    assert r.json()['is_current'] and r.json()['immediate_reason'] == 'Exigência legal'
    state = _state(api)
    assert state['terms']['version'] == '9.0' and not state['terms']['accepted_at'] and not state['upcoming_terms']
    assert len(_notices(user)) == 2


def test_nova_publicacao_substitui_a_agendada_e_recomeca_o_aviso(boss, person, freeze):
    _, api = person
    first = _publish(boss).json()
    freeze(NOW + timedelta(hours=2))
    _publish(boss, '9.1')
    assert _state(api)['upcoming_terms']['version'] == '9.1'
    freeze(NOW + timedelta(days=30, hours=1))        # a data da primeira passou: ela não entra
    assert streamer_terms.promote_due() == 0
    freeze(NOW + timedelta(days=30, hours=2))
    assert streamer_terms.promote_due() == 1
    with tx() as conn:
        assert not one(conn, 'select is_current from policy_documents where id=%s', (first['id'],))['is_current']
        assert streamer_link.current_terms(conn)['version'] == '9.1'


def test_quem_se_vincula_no_prazo_tambem_e_avisado(boss):
    _publish(boss)
    _, user, api = _linked(boss, 'depois604')
    assert len(_notices(user)) == 1 and _state(api)['upcoming_terms']['version'] == '9.0'


def test_mudar_o_prazo_de_retencao_mantem_o_texto_anterior_ate_a_vigencia(boss, person, freeze):
    user, api = person
    with tx() as conn:
        version = streamer_link.current_terms(conn)['version']
    old_rule = 'continua retido'
    assert _set(boss, 'streamer_retained_expiry_days', 90).status_code == 200
    state = _state(api)
    assert state['terms']['version'] == version and state['terms']['accepted_at']
    assert old_rule in state['terms']['body'] and state['retention']['days'] == 0
    assert 'Se em 90 dias' in state['upcoming_terms']['body']
    assert old_rule in api.get('/policies/streamer_terms').json()['body']
    with tx() as conn:          # o aceite antigo não traz o prazo novo: nada corre
        assert streamer_retention._accepted_with_rule(conn, user['id'], 'Se em 90 dias') is None
    assert _set(boss, 'streamer_retained_expiry_days', 60).status_code == 200     # muda de novo antes da data
    assert old_rule in _state(api)['terms']['body'] and 'Se em 60 dias' in _state(api)['upcoming_terms']['body']
    freeze(timeutil.now() + timedelta(days=30))
    state = _state(login(user))       # a sessão anterior venceu
    assert 'Se em 60 dias' in state['terms']['body'] and not state['terms']['accepted_at']
    assert state['retention']['days'] == 60 and not state['upcoming_terms']
