"""E-mails: documento completo no mesmo desenho, declarado como claro para o celular não escurecer os fundos."""
import re

from app.core.db import all_, tx
from app.migrate import MIGRATIONS_DIR
from app.services.notifications import render


def _templates():
    with tx() as conn:
        return all_(conn, "select code, subject, body_html from notification_templates where channel='email' order by code")


def test_todos_os_modelos_sao_documentos_completos_e_claros():
    templates = _templates()
    assert templates
    for t in templates:
        html = t['body_html']
        assert html.startswith('<!doctype html>'), t['code']
        assert '<meta name="color-scheme" content="light only">' in html, t['code']
        assert '<meta name="supported-color-schemes" content="light only">' in html, t['code']
        assert html.count('<body') == 1 and html.count('</html>') == 1, t['code']
        # fundo da página e do cartão também como imagem: aplicativos que trocam cores não alteram imagens
        assert 'linear-gradient(#f1edf9,#f1edf9)' in html, t['code']
        assert re.search(r'linear-gradient\(#fff(fff)?,#fff(fff)?\)', html), t['code']


def test_modelo_que_era_so_um_trecho_ganha_o_desenho_padrao_sem_perder_o_conteudo():
    """Como as migrações do proprietário gravam: só os parágrafos, sem documento."""
    fragment = ('<p style="margin:0 0 16px">Olá, {nome_usuario}!</p>'
                '<a href="{link}" style="background-color:#6525ad;color:#ffffff">Ver repasse</a>')
    with tx() as conn:
        conn.execute("update notification_templates set body_html=%s, subject='Repasse de {valor} <teste>' "
                     "where code='owner_payout_paid' and channel='email'", (fragment,))
        conn.execute((MIGRATIONS_DIR / '049_emails_tema_claro.sql').read_text(encoding='utf-8'))

    html = {t['code']: t['body_html'] for t in _templates()}['owner_payout_paid']

    assert html.startswith('<!doctype html>') and '<meta name="color-scheme" content="light only">' in html
    assert 'TIME DE FORA' in html and 'Mensagem automática' in html
    assert 'Olá, {nome_usuario}!' in html and 'href="{link}"' in html
    assert 'Repasse de {valor} &lt;teste&gt;</h1>' in html          # título vem do assunto, com os sinais protegidos
    assert html.count('<body') == 1


def test_aplicar_de_novo_nao_duplica():
    before = {t['code']: t['body_html'] for t in _templates()}
    with tx() as conn:
        conn.execute((MIGRATIONS_DIR / '049_emails_tema_claro.sql').read_text(encoding='utf-8'))
    assert {t['code']: t['body_html'] for t in _templates()} == before


def test_todos_os_modelos_podem_ser_preenchidos():
    """O envio preenche os modelos com chaves; qualquer chave solta (CSS, por exemplo) quebraria o e-mail."""
    for t in _templates():
        filled = render(t['body_html'], {}, True)           # sem variáveis: os marcadores continuam como estão
        assert re.findall(r'\{[a-z_]+\}', filled) == re.findall(r'\{[a-z_]+\}', t['body_html']), t['code']
        assert '<style' not in t['body_html'], t['code']
