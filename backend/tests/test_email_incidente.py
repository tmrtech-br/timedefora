"""E-mail de incidente para a equipe (staff_incident): layout padrão, escape e proteção de edições no painel."""
import re

from app.core.db import insert, one, tx
from app.migrate import MIGRATIONS_DIR
from app.services.notifications import render


def _staff_incident_template():
    with tx() as conn:
        return one(conn, "select subject, body_text, body_html, updated_by from notification_templates "
                         "where code='staff_incident' and channel='email'")


def test_modelo_staff_incident_segue_padrao_e_tema_claro():
    t = _staff_incident_template()
    assert t is not None
    assert t['subject'] == '[timedefora] Incidente: {incidente}'
    html = t['body_html']
    assert html.startswith('<!doctype html>')
    assert '<meta name="color-scheme" content="light only">' in html
    assert '<meta name="supported-color-schemes" content="light only">' in html
    assert 'linear-gradient(#f1edf9,#f1edf9)' in html
    assert re.search(r'linear-gradient\(#fff(fff)?,#fff(fff)?\)', html)
    assert 'linear-gradient(#f5effc,#f5effc)' in html
    assert 'linear-gradient(#6525ad,#6525ad)' in html
    assert '<style' not in html
    assert '>Incidente no console</h1>' in html
    assert '[timedefora] Incidente:' not in html
    assert '<strong>Incidente</strong><br>{incidente}' in html
    assert '<strong>Detalhes</strong><br>{detalhe}' in html
    assert '<p style="margin:0 0 18px">Veja e defina a compensação no painel.</p>' in html
    assert 'href="{link}"' in html
    assert 'background-color:#6525ad' in html
    assert '>Abrir no Time de Fora</a>' in html


def test_variaveis_preenchidas_sem_pontuacao_duplicada_e_com_escape():
    t = _staff_incident_template()
    long_detail = ('Reserva ABC123 · Jogo <script>alert("xss")</script> & "Teste" · '
                   'Prazo de preparação esgotado antes de o console ficar pronto. ' + ('x' * 300) + '.')
    variables = {
        'incidente': 'Console PS5-01 <não ficou pronto>',
        'detalhe': long_detail,
        'link': 'https://timedefora.com.br/admin/sessoes',
    }
    html = render(t['body_html'], variables, True)
    text = render(t['body_text'], variables, False)
    subject = render(t['subject'], variables, False)

    assert subject == '[timedefora] Incidente: Console PS5-01 <não ficou pronto>'
    assert '..' not in html
    assert '..' not in text
    assert '<script>' not in html
    assert '&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt; &amp; &quot;Teste&quot;' in html
    assert '&lt;não ficou pronto&gt;' in html
    assert 'href="https://timedefora.com.br/admin/sessoes"' in html
    assert '>Abrir no Time de Fora</a>' in html
    assert 'overflow-wrap:anywhere' in html


def test_migracao_066_idempotente_e_preserva_modelo_editado_no_painel():
    before = _staff_incident_template()
    sql = (MIGRATIONS_DIR / '066_email_incidente.sql').read_text(encoding='utf-8')
    with tx() as conn:
        conn.execute(sql)
    assert _staff_incident_template() == before

    with tx() as conn:
        u = insert(conn, 'users', {
            'full_name': 'Admin Teste', 'username': 'admintest_emailinc',
            'email': 'admintest_emailinc@example.com', 'status': 'active',
        })
        conn.execute("update notification_templates set body_html=%s, updated_by=%s "
                     "where code='staff_incident' and channel='email'", ('<p>Editado no painel</p>', u['id']))
        conn.execute(sql)
    try:
        edited = _staff_incident_template()
        assert edited['body_html'] == '<p>Editado no painel</p>'
    finally:
        with tx() as conn:
            conn.execute("update notification_templates set updated_by=null "
                         "where code='staff_incident' and channel='email'")
            conn.execute(sql)
