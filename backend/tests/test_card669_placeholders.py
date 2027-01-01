"""Card 669-P2: placeholders do percentual retido e recusa de {nome} sem substituição na publicação."""
import pytest
from psycopg.types.json import Jsonb

from app.core.db import one, tx
from app.services import legal

from conftest import admin_api

TEXT = 'Devolvemos {percentual_devolvido_atraso}. Os outros {percentual_retido} ficam retidos.'


@pytest.mark.parametrize('pct,retido,devolvido', [(50, '50%', '50%'), (40, '40%', '60%'), (0, '0%', '100%'),
                                                  (150, '100%', '0%')])     # mesmo limite de refund_policy
def test_percentual_retido_e_devolvido(pct, retido, devolvido):
    text = legal.render_from_settings({'cancel_late_retention_pct': pct}, TEXT)
    assert text == f'Devolvemos {devolvido}. Os outros {retido} ficam retidos.'


@pytest.fixture
def boss(world):
    api, _ = admin_api('super669')
    with tx() as conn:          # publicar exige os dados do fornecedor
        for key, value in (('company_legal_name', 'Time de Fora Ltda'), ('company_document', '11.222.333/0001-81'),
                           ('company_address', 'Rua A, 1, Fortaleza'), ('support_email', 'suporte@exemplo.com')):
            conn.execute('''insert into global_settings(key, value) values (%s, %s)
                            on conflict (key) do update set value=excluded.value''', (key, Jsonb(value)))
        current = one(conn, "select id from policy_documents where kind='cancellation' and is_current")
    yield api
    with tx() as conn:          # `policy_documents` não é limpa entre testes
        conn.execute("delete from policy_documents where kind='cancellation' and version like '669.%%'")
        if current:
            conn.execute('update policy_documents set is_current=true where id=%s', (current['id'],))


def _post(api, version, body, **extra):
    return api.post('/admin/policies', json={'kind': 'cancellation', 'version': version, 'title': 'Política',
                                             'body': body, 'publish': True, **extra})


@pytest.mark.parametrize('body,title', [('Retemos {percentual_inventado}.', 'Política'),
                                        ('Texto de teste sem nenhuma chave.', 'Política {empresa}')])   # título não é renderizado
def test_publicacao_recusa_placeholder_sem_substituicao(boss, body, title):
    r = _post(boss, '669.1', body, title=title)
    assert r.status_code == 409, r.text
    assert 'sem substituição' in r.text
    assert ('{percentual_inventado}' if title == 'Política' else '{empresa}') in r.text
    with tx() as conn:
        assert one(conn, "select 1 from policy_documents where kind='cancellation' and version='669.1'") is None


def test_publicar_rascunho_recusa_placeholder_sem_substituicao(boss):
    r = _post(boss, '669.2', 'Retemos {Percentual_Retido}.', publish=False, requires_legal_review=False)
    assert r.status_code == 201 or r.status_code == 200, r.text
    r = boss.post(f"/admin/policies/{r.json()['id']}/publish", json={})
    assert r.status_code == 409 and '{Percentual_Retido}' in r.text, r.text


@pytest.mark.parametrize('version,body', [('669.3', 'Texto de teste simples, sem chaves.'), ('669.4', TEXT + ' Em {tempo_pagamento} min.')])
def test_texto_sem_placeholder_desconhecido_segue_publicando(boss, version, body):
    r = _post(boss, version, body)
    assert r.status_code in (200, 201), r.text
