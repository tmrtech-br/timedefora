"""Card 597 (pacote 2b): testes unitários dos 3 e-mails de cadastro de recebimento (Stripe teste)."""
import re

from app.services import notifications


def _render_email(code: str, variables: dict) -> tuple[str, str, str]:
    tpl = notifications._template(None, code, 'email')
    assert tpl is not None, f'template ausente: {code}'
    subject = notifications.render(tpl['subject'], variables, False)
    text = notifications.render(tpl['body_text'], variables, False)
    body_html = notifications.render(tpl['body_html'], variables, True)
    return subject, text, body_html


def _assert_base_layout(body_html: str) -> None:
    assert body_html.startswith('<!doctype html>')
    assert 'color-scheme:light only' in body_html
    assert 'TIME DE FORA' in body_html
    assert 'TDF' in body_html
    assert '#22123d' in body_html and '#50248b' in body_html
    assert 'Mensagem automática da equipe Time de Fora.' in body_html
    assert '<style' not in body_html.lower()


def test_email_codigo_cadastro_recebimento():
    code = '48291736'
    subject, text, body_html = _render_email(
        'stripe_onboarding_code',
        {'nome_usuario': 'dono_teste', 'codigo': code, 'validade': '5 minutos', 'site': 'https://timedefora.com.br'},
    )
    assert subject == 'Código para o cadastro de recebimento'
    _assert_base_layout(body_html)
    assert code in body_html and code in text
    assert 'font-size:32px' in body_html
    assert '5 minutos' in body_html and '5 minutos' in text
    assert 'Não compartilhe este código' in body_html
    assert 'Não compartilhe este código' in text
    # Nunca enviar link contendo o código nem link direto do Stripe por e-mail.
    hrefs = re.findall(r'href="([^"]*)"', body_html)
    assert all(code not in h for h in hrefs)
    assert 'connect.stripe.com' not in body_html and 'connect.stripe.com' not in text
    assert 'cpf' not in body_html.lower() and 'sk_test' not in body_html.lower()


def test_email_lembrete_cadastro_recebimento():
    subject, text, body_html = _render_email(
        'stripe_onboarding_reminder',
        {'nome_usuario': 'dono_teste', 'link': 'https://timedefora.com.br/recebimentos', 'site': 'https://timedefora.com.br'},
    )
    assert subject == 'Conclua seu cadastro para receber repasses'
    _assert_base_layout(body_html)
    assert 'href="https://timedefora.com.br/recebimentos"' in body_html
    assert 'Completar cadastro' in body_html
    assert '#6525ad' in body_html
    assert 'Pix não muda' in body_html and 'Pix não muda' in text
    assert 'connect.stripe.com' not in body_html


def test_email_aviso_status_cadastro_recebimento_escapa_html():
    subject, text, body_html = _render_email(
        'stripe_account_status',
        {
            'nome_usuario': 'dono<script>',
            'aviso': 'A situação do seu cadastro de recebimento agora é: ativo.',
            'link': 'https://timedefora.com.br/recebimentos',
            'site': 'https://timedefora.com.br',
        },
    )
    assert subject == 'Aviso sobre o seu cadastro de recebimento'
    _assert_base_layout(body_html)
    assert '<script>' not in body_html
    assert 'dono&lt;script&gt;' in body_html
    assert 'A situação do seu cadastro de recebimento agora é: ativo.' in body_html
    assert 'href="https://timedefora.com.br/recebimentos"' in body_html
    assert '#6525ad' in body_html
    assert 'Pix não muda' in body_html and 'Pix não muda' in text
    assert 'suporte' in body_html.lower()


def test_notificacoes_in_app_curtas_sem_url_crua_nem_assinatura():
    for code, variables in (
        ('stripe_onboarding_reminder', {'nome_usuario': 'dono_teste', 'link': 'https://timedefora.com.br/recebimentos'}),
        ('stripe_account_status', {
            'nome_usuario': 'dono_teste',
            'aviso': 'A situação do seu cadastro de recebimento agora é: ativo.',
            'link': 'https://timedefora.com.br/recebimentos',
        }),
    ):
        tpl = notifications._template(None, code, 'in_app')
        assert tpl is not None
        rendered = notifications.render(tpl['body_text'], variables, False)
        assert '\n' not in rendered
        assert 'http' not in rendered
        assert 'Equipe Time de Fora' not in rendered
        assert 'Pix não muda' in rendered
        if code == 'stripe_account_status':
            assert 'Se não foi você, fale com o suporte imediatamente.' in rendered

