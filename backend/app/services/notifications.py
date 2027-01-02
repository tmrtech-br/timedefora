"""Notificações in-app e e-mail: templates, preferências, deduplicação, fila de entrega com backoff."""
import html
import logging
import string
import traceback
from datetime import timedelta
from pathlib import Path

from psycopg.types.json import Jsonb

from ..config import settings
from ..core import timeutil
from ..core.db import get_pool, tx
from . import email_quota
from .email_provider import EmailSendError, send_email

log = logging.getLogger('locaplay.notifications')
SENDING_LEASE = timedelta(minutes=5)   # prazo da reserva 'sending' antes de a entrega voltar à fila

# Eventos cujo e-mail é transacional essencial (não depende de preferência opcional).
ESSENTIAL_EMAIL = {'payout_delay_changed', 'verify_email', 'email_change', 'password_reset', 'password_changed', 'payout_destination_changed', 'payout_destination_confirmation', 'payment_approved', 'stripe_onboarding_code', 'stripe_account_status', 'stripe_money_alert', 'stripe_payout_summary', 'streamer_access', 'streamer_retention', 'retained_value', 'streamer_terms',
                   'payment_rejected', 'hold_expired', 'turn_soon_5', 'turn_ready', 'reservation_cancelled',
                   'refund_completed', 'needs_resolution', 'multiplayer_resolution', 'multiplayer_free_cancelled', 'multiplayer_preparation_failed', 'console_failure', 'schedule_changed', 'new_login',
                   'console_not_ready', 'staff_incident', 'streamer_partnership_staff_return_held', 'streamer_partnership_staff_pause_ending', 'owner_sale_completed', 'owner_interest', 'owner_enrolled', 'profile_adequacy_expired',
                   'owner_profile_interrupted', 'staff_profile_interrupted',
                   'profile_rejected', 'wrong_game_ended'}
OPTIONAL_EMAIL_PREF = {'queue_changed': 'email_queue_updates', 'turn_soon_15': 'email_reminders',
                       'turn_soon_10': 'email_reminders', 'turn_soon_1': 'email_reminders'}
NO_EMAIL = {'session_ending', 'session_started', 'session_ended'}
# Destino do botão quando a fila não traz `link`: a função do banco (migração 134) enfileira sem ele.
DEFAULT_EMAIL_LINK = {'multiplayer_resolution': '/sessoes'}


class _SafeDict(dict):
    def __missing__(self, key):
        return '{' + key + '}'


def render(template: str, variables: dict, escape: bool) -> str:
    vals = {k: (html.escape(str(v)) if escape else str(v)) for k, v in variables.items()}
    text = string.Formatter().vformat(template, (), _SafeDict(vals))
    mark = vals.get('marca_teste')  # repasse de teste (card 584): assunto e corpo avisam que nada foi enviado
    if not mark or not text:
        return text
    return (f'<p><b>[{mark}] Nenhum Pix foi enviado.</b></p>' if escape else f'[{mark}] ') + text


def _email_layout(heading: str, content_html: str, *, title: str | None = None) -> str:
    """Layout padrão dos e-mails transacionais Time de Fora (sem <style> com chaves para vformat)."""
    page_title = html.escape(title or f'{heading} | Time de Fora')
    safe_heading = html.escape(heading)
    return (
        '<!doctype html>'
        '<html lang="pt-BR" style="color-scheme:light only">'
        '<head>'
        '<meta charset="utf-8">'
        '<meta name="color-scheme" content="light only">'
        '<meta name="supported-color-schemes" content="light only">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{page_title}</title>'
        '</head>'
        '<body style="margin:0;padding:0;background-color:#f1edf9;'
        'background-image:linear-gradient(#f1edf9,#f1edf9);color:#23163c;'
        'font-family:Arial,Helvetica,sans-serif">'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" '
        'style="background-color:#f1edf9;background-image:linear-gradient(#f1edf9,#f1edf9)">'
        '<tr><td align="center" style="padding:24px 12px">'
        '<!--[if mso]><table role="presentation" width="560" cellspacing="0" cellpadding="0"><tr><td><![endif]-->'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" '
        'style="max-width:560px;background-color:#ffffff;background-image:linear-gradient(#ffffff,#ffffff);'
        'border:1px solid #dfd5f1;border-radius:20px;border-collapse:separate">'
        '<tr><td bgcolor="#22123d" style="padding:26px;border-radius:19px 19px 0 0;'
        'background-color:#22123d;background-image:linear-gradient(120deg,#22123d 15%,#50248b 100%);color:#ffffff">'
        '<table role="presentation" cellspacing="0" cellpadding="0" style="margin:0 0 16px">'
        '<tr>'
        '<td bgcolor="#6525ad" style="padding:5px 9px;border-radius:8px;background-color:#6525ad;'
        'background-image:linear-gradient(135deg,#8d3cf7,#29d6f0);color:#ffffff;'
        'font-size:12px;font-weight:bold;letter-spacing:0.8px">TDF</td>'
        '<td style="padding-left:10px;color:#e7c7ff;font-size:14px;font-weight:bold;letter-spacing:1.2px">'
        'TIME DE FORA</td>'
        '</tr></table>'
        f'<h1 style="margin:0;font-size:26px;line-height:1.2;color:#ffffff">{safe_heading}</h1>'
        '</td></tr>'
        '<tr><td style="padding:24px 26px;color:#23163c;font-size:16px;line-height:1.6;overflow-wrap:anywhere">'
        f'{content_html}'
        '</td></tr>'
        '<tr><td style="padding:16px 26px;border-top:1px solid #efe7f9;color:#58436e;'
        'font-size:13px;line-height:1.5">'
        'Mensagem automática da equipe Time de Fora.'
        '</td></tr>'
        '</table>'
        '<!--[if mso]></td></tr></table><![endif]-->'
        '</td></tr></table></body></html>'
    )


def _email_button(href: str, label: str, *, margin: str = '0 0 20px') -> str:
    safe_label = html.escape(label)
    return (
        f'<table role="presentation" cellspacing="0" cellpadding="0" style="margin:{margin}">'
        '<tr><td bgcolor="#6525ad" style="border-radius:10px;background-color:#6525ad;'
        'background-image:linear-gradient(#6525ad,#6525ad)">'
        f'<a href="{href}" style="display:inline-block;padding:14px 22px;border:1px solid #6525ad;'
        'border-radius:10px;color:#ffffff;font-size:16px;line-height:1.25;font-weight:bold;'
        f'text-decoration:none">{safe_label}</a>'
        '</td></tr></table>'
    )


def _email_callout(content_html: str) -> str:
    return (
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="margin:0 0 18px">'
        '<tr><td bgcolor="#f5effc" style="padding:14px 16px;border-left:3px solid #ad76e7;border-radius:8px;'
        'background-color:#f5effc;background-image:linear-gradient(#f5effc,#f5effc);'
        f'color:#392650;font-size:14px;line-height:1.55">{content_html}</td></tr></table>'
    )


def _email_code_box(placeholder: str = '{codigo}') -> str:
    return (
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="margin:18px 0">'
        '<tr><td align="center" bgcolor="#efe4ff" style="padding:18px 12px;border:1px solid #d9bdfa;'
        'border-radius:12px;background-color:#efe4ff;background-image:linear-gradient(#efe4ff,#efe4ff);'
        "color:#45147e;font-family:Consolas,'Courier New',monospace;font-size:32px;"
        f'font-weight:bold;letter-spacing:0.22em;white-space:nowrap">{placeholder}</td></tr></table>'
    )


def _notice_email(subject: str, blocks: list[tuple[str, str]], href: str, label: str) -> tuple[str, str]:
    """Aviso no layout padrão: saudação, parágrafos curtos, destaque e botão. Devolve (texto, HTML).

    Blocos: `p` (parágrafo), `callout` (destaque; aceita <strong> e <br>) e `code` (caixa do código).
    """
    text, content = ['Olá, {nome_usuario}!'], [
        '<p style="margin:0 0 12px;font-size:17px;line-height:1.5"><strong>Olá, {nome_usuario}!</strong></p>']
    for kind, value in blocks:
        text.append(value.replace('<br>', '\n').replace('<strong>', '').replace('</strong>', ''))
        if kind == 'callout':
            content.append(_email_callout(value))
        elif kind == 'code':
            content.append(_email_code_box(value))
        else:
            content.append(f'<p style="margin:0 0 16px">{value}</p>')
    text += [f'{label}: {href}', 'Equipe Time de Fora']
    # O botão é o último elemento: sem margem, para não sobrar espaço antes do rodapé.
    content.append(_email_button(href, label, margin='0'))
    return '\n\n'.join(text), _email_layout(subject, ''.join(content))


def _paragraph_notice(subject: str, paragraphs: list[str], label: str, *, text_prefix: str = '') -> dict:
    """Aviso curto em parágrafos: HTML no layout padrão; o texto simples é o mesmo em um só parágrafo."""
    _, body_html = _notice_email(subject, [('p', p) for p in paragraphs], '{link}', label)
    return {'subject': subject, 'body_text': text_prefix + ' '.join(paragraphs), 'body_html': body_html}


def _template(conn, code: str, channel: str) -> dict | None:
    if code.startswith('streamer_partnership_') and channel in ('email', 'in_app'):   # card 666
        from . import streamer_partnership_notices
        return streamer_partnership_notices.template(code, channel)
    if code == 'streamer_review_held' and channel in ('email', 'in_app'):
        return _paragraph_notice('Comissão retida para análise', [
            'Uma comissão da reserva {codigo} está retida para análise. Motivo: {motivo}.',
            'Prazo de análise: até {prazo}, contado desde a retenção. Avisaremos o resultado.',
            'Após o prazo, a liberação pode aguardar enquanto houver incidente, cancelamento ou remarcação em aberto.'], 'Acessar o site')
    if code == 'streamer_review_released' and channel in ('email', 'in_app'):
        return _paragraph_notice('Análise de comissão concluída', [
            'A análise da comissão da reserva {codigo} terminou: o valor foi liberado.',
            'O recebimento continua sujeito às condições do repasse.'], 'Acessar o site')
    if code == 'streamer_review_rejected' and channel in ('email', 'in_app'):
        return _paragraph_notice('Análise de comissão concluída', [
            'A análise da comissão da reserva {codigo} terminou: a comissão foi rejeitada.',
            'Fundamento: {motivo}.'], 'Acessar o site')
    if code == 'streamer_review_cancelled' and channel in ('email', 'in_app'):
        return _paragraph_notice('Análise de comissão concluída', [
            'A análise da comissão da reserva {codigo} terminou: a comissão foi cancelada.',
            'Motivo da análise: {motivo}. Se precisar de esclarecimentos, procure o suporte.'], 'Acessar o site')
    if code == 'multiplayer_preparation_failed' and channel in ('email', 'in_app'):
        return _paragraph_notice('Reserva multiplayer indisponível', [
            'O console da reserva {codigo} não ficou pronto. Seu tempo não foi consumido.',
            'A equipe foi avisada e vai tratar a resolução da reserva.'], 'Ver minhas sessões')
    if code == 'multiplayer_free_cancelled' and channel in ('email', 'in_app'):
        return _paragraph_notice('Reserva multiplayer cancelada', [
            'O segundo controle da reserva {codigo} não pôde ser preparado e a reserva foi cancelada.',
            'Nada foi cobrado. Nossa equipe vai tratar o atendimento manualmente.'], 'Ver minhas sessões')
    if code == 'multiplayer_resolution' and channel in ('email', 'in_app'):
        return _paragraph_notice('Reserva multiplayer indisponível', [
            'A conta do segundo jogador da reserva {codigo} está indisponível.',
            'Se houver pagamento, solicite o estorno integral ou procure a equipe de suporte.'], 'Ver minhas sessões')
    if code == 'refund_resolution' and channel in ('email', 'in_app'):
        return _paragraph_notice('Reembolso da reserva em análise', [
            'O reembolso da reserva {codigo} está em análise.',
            'Entre em contato com o suporte para resolver sua reserva.'], 'Falar com o suporte')
    if code == 'stripe_onboarding_code' and channel in ('email', 'in_app'):
        subject = 'Código para o cadastro de recebimento'
        body_text = (
            'Olá, {nome_usuario}!\n\n'
            'Use o código abaixo no site para abrir o seu cadastro de recebimento (Stripe, ambiente de teste):\n\n'
            '{codigo}\n\n'
            'Este código vale por {validade} e só pode ser usado uma vez.\n'
            'Não compartilhe este código com ninguém. A equipe Time de Fora nunca pede este código.\n'
            'Se não foi você, ignore este e-mail e revise as sessões no seu perfil.\n\n'
            'Equipe Time de Fora'
        )
        body_html = _email_layout(
            subject,
            '<p style="margin:0 0 12px;font-size:17px;line-height:1.5"><strong>Olá, {nome_usuario}!</strong></p>'
            '<p style="margin:0 0 16px">Digite o código abaixo no site para abrir o seu cadastro de recebimento '
            '(Stripe, ambiente de teste):</p>'
            + _email_code_box('{codigo}')
            + '<p style="margin:0 0 18px">Este código vale por <strong>{validade}</strong> e só pode ser usado uma vez.</p>'
            + _email_callout(
                '<strong>Não compartilhe este código.</strong><br>'
                'A equipe Time de Fora nunca pede este código por mensagem, telefone ou e-mail. '
                'Se não foi você, ignore este e-mail e revise as sessões ativas no seu perfil.'
            ),
        )
        return {'subject': subject, 'body_text': body_text, 'body_html': body_html}
    if code == 'stripe_onboarding_reminder' and channel in ('email', 'in_app'):
        subject = 'Conclua seu cadastro para receber repasses'
        if channel == 'in_app':
            short_text = 'Falta concluir o seu cadastro de recebimento no Stripe (ambiente de teste). O repasse atual por Pix não muda.'
            return {'subject': subject, 'body_text': short_text, 'body_html': ''}
        body_text = (
            'Olá, {nome_usuario}!\n\n'
            'Falta concluir o seu cadastro de recebimento no Stripe (ambiente de teste). '
            'Entre no site e toque em "Completar cadastro no Stripe":\n{link}\n\n'
            'O repasse atual por Pix não muda.\n\n'
            'Equipe Time de Fora'
        )
        body_html = _email_layout(
            subject,
            '<p style="margin:0 0 12px;font-size:17px;line-height:1.5"><strong>Olá, {nome_usuario}!</strong></p>'
            '<p style="margin:0 0 20px">Falta concluir o seu cadastro de recebimento no Stripe (ambiente de teste). '
            'Entre na página de recebimentos pelo botão abaixo para continuar.</p>'
            + _email_button('{link}', 'Completar cadastro')
            + _email_callout(
                '<strong>O repasse atual por Pix não muda.</strong><br>'
                'Este cadastro é apenas para o ambiente de teste do Stripe e não altera a sua chave Pix cadastrada.'
            )
            + '<p style="margin:0;color:#58436e;font-size:13px;line-height:1.55">'
              'Se o botão não abrir, copie este endereço e cole no navegador:<br>'
              '<a href="{link}" style="color:#6525ad;text-decoration:underline;word-wrap:break-word;word-break:break-all">'
              '{link}</a></p>',
        )
        return {'subject': subject, 'body_text': body_text, 'body_html': body_html}
    if code == 'stripe_account_status' and channel in ('email', 'in_app'):
        subject = 'Aviso sobre o seu cadastro de recebimento'
        if channel == 'in_app':
            short_text = (
                '{aviso} (Stripe, ambiente de teste.) O repasse atual por Pix não muda. '
                'Se não foi você, fale com o suporte imediatamente.'
            )
            return {'subject': subject, 'body_text': short_text, 'body_html': ''}
        body_text = (
            'Olá, {nome_usuario}!\n\n'
            '{aviso} (Stripe, ambiente de teste.)\n'
            'O repasse atual por Pix não muda.\n\n'
            'Acompanhe em: {link}\n\n'
            'Se não foi você, fale com o suporte imediatamente e revise as sessões no seu perfil.\n\n'
            'Equipe Time de Fora'
        )
        body_html = _email_layout(
            subject,
            '<p style="margin:0 0 12px;font-size:17px;line-height:1.5"><strong>Olá, {nome_usuario}!</strong></p>'
            '<p style="margin:0 0 16px">Houve uma atualização no seu cadastro de recebimento '
            '(Stripe, ambiente de teste):</p>'
            + _email_callout('<strong>Atualização</strong><br>{aviso}')
            + '<p style="margin:0 0 20px">O repasse atual por Pix não muda.</p>'
            + _email_button('{link}', 'Ver meu cadastro')
            + '<p style="margin:0;color:#58436e;font-size:14px;line-height:1.55">'
              '<strong>Não reconhece esta ação?</strong> Fale com o suporte imediatamente e revise as sessões ativas no seu perfil.</p>',
        )
        return {'subject': subject, 'body_text': body_text, 'body_html': body_html}
    if code == 'streamer_application' and channel == 'in_app':   # card 612: sino, sem dado do candidato
        return {'subject': 'Nova candidatura de streamer',
                'body_text': 'Há uma candidatura confirmada aguardando análise.', 'body_html': ''}
    if code == 'streamer_applications_digest' and channel == 'email':   # card 612: resumo diário da equipe
        subject = 'Candidaturas de streamer aguardando análise'
        return {'subject': subject,
                'body_text': 'Olá, {nome_usuario}!\n\n{resumo}.\n\nAbra a fila: {link}\n\nEquipe Time de Fora',
                'body_html': _email_layout(
                    subject,
                    '<p style="margin:0 0 12px;font-size:17px;line-height:1.5"><strong>Olá, {nome_usuario}!</strong></p>'
                    '<p style="margin:0 0 20px">{resumo}.</p>' + _email_button('{link}', 'Abrir a fila'))}
    # Templates em código para disponibilizar a proteção sem migration/seed em produção.
    # Usam a mesma fila, renderização com escape e identidade dos e-mails transacionais.
    terms_subject = 'Termos do Streamer: nova versão'
    terms_in_app = 'Olá, {nome_usuario}! {aviso} Veja em {site}/streamer.'
    terms_button = ('{site}/streamer', 'Abrir os termos')
    account_button = ('{site}/perfil', 'Revisar minha conta')
    # código: (assunto, texto do aviso no site, blocos do e-mail, botão)
    payout_templates = {
        'payout_delay_changed': (
            'Prazo dos repasses atualizado',
            'Olá, {nome_usuario}! {aviso} Confira seus repasses em {link}.',
            [('callout', '{aviso}'), ('p', 'Confira os detalhes na sua conta.')],
            ('{link}', 'Ver detalhes')),
        'streamer_access': (
            'Parceria de streamer: acesso da conta',
            'Olá, {nome_usuario}! {aviso} Se isso não era esperado, fale com o suporte.',
            [('p', '{aviso}'), ('p', 'Se isso não era esperado, fale com o suporte.')],
            ('{link}', 'Abrir minha conta')),
        'streamer_retention': (
            'Comissão de streamer: atenção ao seu cadastro',
            'Olá, {nome_usuario}! {aviso} Veja a situação em {site}/streamer.',
            [('callout', '{aviso}')],
            ('{site}/streamer', 'Ver meu cadastro')),
        # `streamer_terms` atende as entregas enfileiradas antes do card 615, que só têm {aviso}.
        'streamer_terms': (terms_subject, terms_in_app, [('p', '{aviso}')], terms_button),
        'streamer_terms_scheduled': (
            terms_subject, terms_in_app,
            [('p', 'Há uma nova versão dos Termos do Streamer (versão {versao}).{mudanca}'),
             ('callout', '<strong>Passa a valer em {data_vigencia}.</strong><br>'
                         'Até lá continua valendo a versão atual.'),
             ('p', 'A partir dessa data será preciso ler e aceitar a nova versão na página do streamer.')],
            terms_button),
        'streamer_terms_now': (
            terms_subject, terms_in_app,
            [('p', 'Os Termos do Streamer mudaram (versão {versao}).{mudanca}'),
             ('callout', '<strong>Já estão valendo desde {data_vigencia}.</strong>'),
             ('p', 'Leia e aceite a nova versão na página do streamer.')],
            terms_button),
        'payout_destination_confirmation': (
            'Confirme a alteração do destino de repasse',
            'Olá, {nome_usuario}! Seu código para alterar o destino de repasse é {codigo}. '
            'Expira em {validade} e só pode ser usado uma vez. Não compartilhe este código. '
            'Se não foi você, ignore este e-mail e revise as sessões no seu perfil.',
            [('p', 'Use o código abaixo para alterar o destino de repasse:'), ('code', '{codigo}'),
             ('p', 'Expira em <strong>{validade}</strong> e só pode ser usado uma vez.'),
             ('callout', '<strong>Não compartilhe este código.</strong><br>'
                         'Se não foi você, ignore este e-mail e revise as sessões no seu perfil.')],
            account_button),
        'payout_destination_changed': (
            'Alerta de segurança: destino de repasse alterado',
            'Olá, {nome_usuario}! O destino de repasse foi alterado em {quando}. '
            'Tipo: {tipo}. Destino: {destino}. '
            'Se não foi você, revise as sessões no seu perfil e entre em contato com o suporte imediatamente.',
            [('p', 'O destino de repasse foi alterado.'),
             ('callout', '<strong>Alterado em {quando}</strong><br>Tipo: {tipo}<br>Destino: {destino}'),
             ('p', 'Se não foi você, revise as sessões no seu perfil e entre em contato com o suporte '
                   'imediatamente.')],
            account_button),
        'retained_value': (
            '{assunto}',
            'Olá, {nome_usuario}! {frase} Total esperando por você: {valor}. {prazo}',
            [('p', '{frase}'),
             ('callout', '<strong>Total esperando por você: {valor}</strong><br>{quantidade}'),
             ('p', 'Para receber, entre no site, abra Configurações de recebimento e {como}. O valor sai no '
                   'repasse seguinte.'),
             ('p', '{prazo} Esse dinheiro não fica com o Time de Fora.'),
             ('p', 'Nunca pedimos sua senha por e-mail. Dúvidas? Fale com o suporte pelo site.')],
            ('{link}', 'Ver meu extrato')),
        'owner_settlement_rejected': (
            'Atualização sobre apuração de repasse',
            'A apuração da reserva {codigo} foi encerrada sem repasse após revisão da equipe. '
            'Em caso de dúvida, fale com o suporte.',
            [('p', 'A apuração da reserva <strong>{codigo}</strong> foi encerrada sem repasse após revisão '
                   'da equipe.'), ('p', 'Em caso de dúvida, fale com o suporte.')],
            account_button),
    }
    if code == 'wrong_game_ended' and channel in ('email', 'in_app'):
        return _paragraph_notice('Sessão encerrada: não conseguimos abrir o seu jogo', [
            'O console não estava com {jogo}, o jogo da sua reserva {codigo}, e não conseguimos corrigir.',
            'Encerramos a sessão. {devolucao}'], 'Ver a reserva', text_prefix='Olá, {nome_usuario}! ')
    if code == 'stripe_money_alert' and channel in ('email', 'in_app'):
        return _paragraph_notice('Atenção: transferência no Stripe',
                                 ['Stripe (ambiente de teste), {codigo}: {aviso}'], 'Ver repasses')
    if code == 'stripe_batch_report' and channel in ('email', 'in_app'):
        return _paragraph_notice('Relatório semanal do repasse', [
            'Lote de {data} (Stripe, ambiente de teste) fechado: {vendas} venda(s), {enviado} enviados, '
            '{retido} retidos, {falhas} falha(s).',
            'O relatório está em Repasses.'], 'Ver repasses')
    if code == 'stripe_payout_summary' and channel in ('email', 'in_app'):
        return _paragraph_notice('Seu repasse semanal', [
            'Repasse de {data} (Stripe, ambiente de teste): {enviado} em {vendas} venda(s). Retido: {retido}.{motivo}',
            'O repasse por Pix não muda.'], 'Ver meu cadastro', text_prefix='Olá, {nome_usuario}! ')
    if code in payout_templates and channel in ('email', 'in_app'):
        subject, in_app_body, blocks, button = payout_templates[code]
        if channel == 'in_app':
            return {'subject': subject, 'body_text': in_app_body, 'body_html': ''}
        body_text, body_html = _notice_email(subject, blocks, *button)
        return {'subject': subject, 'body_text': body_text, 'body_html': body_html}
    return conn.execute('select * from notification_templates where code=%s and channel=%s and active',
                        (code, channel)).fetchone()


def notify(conn, user_id: str, event: str, variables: dict, dedupe: str, link: str | None = None,
           template: str | None = None, email_to: str | None = None, in_app: bool = True, email: bool = True) -> None:
    """Enfileira notificação. Idempotente por dedupe (evento+entidade+canal)."""
    template = template or event
    user = conn.execute('select id, email, full_name, username, status from users where id=%s', (user_id,)).fetchone()
    if not user or user['status'] == 'deleted':
        return
    prefs = conn.execute('select * from notification_preferences where user_id=%s', (user_id,)).fetchone() or {}
    base = {'nome_usuario': user['username'], 'site': settings.frontend_url, **variables}
    if link:
        base['link'] = settings.frontend_url.rstrip('/') + link
    if in_app and prefs.get('in_app_enabled', True):
        t = _template(conn, template, 'in_app')
        if t:
            conn.execute(
                'insert into notifications(user_id, event_code, title, body, link, dedupe_key) values (%s,%s,%s,%s,%s,%s) '
                'on conflict (dedupe_key) do nothing',
                (user_id, event, render(t['subject'], base, False), render(t['body_text'], base, False), link, f'{dedupe}:in_app'))
    if not email or event in NO_EMAIL:
        return
    pref_col = OPTIONAL_EMAIL_PREF.get(event)
    if event not in ESSENTIAL_EMAIL and pref_col and not prefs.get(pref_col, True):
        return
    if _template(conn, template, 'email') is None:
        return
    conn.execute(
        'insert into notification_deliveries(user_id, channel, event_code, template_code, dedupe_key, to_address, payload, next_attempt_at) '
        "values (%s,'email',%s,%s,%s,%s,%s,%s) on conflict (dedupe_key) do nothing",
        (user_id, event, template, f'{dedupe}:email', email_to or user['email'], Jsonb(base), timeutil.now()))


def process_deliveries(limit: int = 50, only_id: str | None = None) -> dict:
    """Lease em next_attempt_at; lock de linha protege o envio, inclusive após vencer.

    Resend deduplica por delivery.id por 24h. SMTP e crashes sem recibo persistido
    mantêm semântica at-least-once; dedupe_key só deduplica o enfileiramento.
    """
    sent = failed = 0
    pool = get_pool()
    with tx() as conn:
        now = timeutil.now()
        scope = "and id=%s " if only_id else ''
        params = (now, only_id, limit) if only_id else (now, limit)
        # Uma queda na última tentativa também precisa liberar account_deletion.
        exhausted = conn.execute(
            "select id from notification_deliveries where status='sending' "
            "and attempts >= max_attempts and sent_at is null and provider_message_id is null "
            "and next_attempt_at <= %s " + scope +
            "order by next_attempt_at limit %s for update skip locked", params).fetchall()
        for r in exhausted:
            conn.execute("update notification_deliveries set status='failed', last_error=%s where id=%s",
                         ('Lease expirado na última tentativa; aceite desconhecido', r['id']))
        rows = conn.execute(
            "select * from notification_deliveries where status in ('pending','failed','sending') "
            "and (attempts < max_attempts or sent_at is not null or provider_message_id is not null) "
            "and next_attempt_at <= %s " + scope +
            # Adiados por cota vão para o fim: não podem tomar o limit=5 das rotas que mandam código de verificação.
            "order by coalesce(starts_with(last_error, %s), false), next_attempt_at limit %s for update skip locked",
            (*params[:-1], email_quota.DEFERRED_PREFIX, limit)).fetchall()
        for r in rows:
            r['attempts'] += 1
            conn.execute("update notification_deliveries set status='sending', attempts=%s, next_attempt_at=%s where id=%s",
                         (r['attempts'], now + SENDING_LEASE, r['id']))
    for r in rows:
        pid, accepted_at = r['provider_message_id'], r['sent_at']
        try:
            # A reserva pode ter sido retomada enquanto outro item do lote era enviado.
            # O lock dura até persistir sent: outro worker usa SKIP LOCKED mesmo se o lease vencer.
            with tx() as conn:
                current = conn.execute(
                    "select * from notification_deliveries where id=%s and status='sending' "
                    "and attempts=%s for update skip locked", (r['id'], r['attempts'])).fetchone()
                if not current:
                    continue
                if accepted_at is None and pid is None:
                    if current.get('event_code') == 'streamer_review_held':
                        from . import streamer_review_notices
                        try:
                            event_id = __import__('uuid').UUID(current['dedupe_key'].split(':')[1])
                        except (ValueError, IndexError, AttributeError):
                            raise EmailSendError('Identificador do aviso inválido') from None
                        closed = conn.execute("""select 1 from streamer_review_history e
                            join streamer_review_holds h on h.id=e.hold_id
                            join streamer_commissions c on c.id=h.commission_id
                            where e.id=%s and h.ended_at is not null""", (event_id,)).fetchone()
                        latest = conn.execute(f"""select c.hold_reason,
                            case when b.basis='bank_dispute' or {streamer_review_notices.streamer_commissions.external_facts_sql('c')}
                                 then 'bank_dispute' else h.original_basis end original_basis,
                            h.original_days,h.original_external_days,h.original_day_type,h.original_external_day_type
                            from streamer_review_history e
                            join streamer_review_holds h on h.id=e.hold_id
                            join streamer_commissions c on c.id=h.commission_id
                            left join streamer_review_basis b on b.hold_id=h.id where e.id=%s""", (event_id,)).fetchone()
                        if (closed or not latest or streamer_review_notices._category(latest['hold_reason']) != current['payload'].get('motivo')
                                or streamer_review_notices._deadline(latest) != current['payload'].get('prazo')):
                            conn.execute("update notification_deliveries set status='skipped' where id=%s", (r['id'],))
                            continue
                    if current.get('event_code') == 'streamer_partnership_end_notice':
                        from . import streamer_partnership_notices
                        payload = streamer_partnership_notices.refresh_email(conn, current)
                        if payload is None:
                            conn.execute("update notification_deliveries set status='skipped' where id=%s", (r['id'],))
                            continue
                        r = {**r, 'payload': payload}
                    t = _template(conn, r['template_code'], 'email')
                    if not t:
                        raise EmailSendError('Template ausente')
                    options = ({'idempotency_key': f"notification/{r['id']}"}
                               if settings.email_provider == 'resend' else {})
                    variables = r['payload']
                    default_link = DEFAULT_EMAIL_LINK.get(r['template_code'])
                    if default_link and not variables.get('link'):
                        variables = {**variables, 'link': settings.frontend_url.rstrip('/') + default_link}
                    pid = send_email(r['to_address'], render(t['subject'], variables, False),
                                     render(t['body_text'], variables, False),
                                     render(t['body_html'] or '', variables, True), **options)
                    accepted_at = timeutil.now()
                conn.execute("update notification_deliveries set status='sent', sent_at=%s, provider_message_id=%s, last_error=null where id=%s",
                             (accepted_at or timeutil.now(), pid, r['id']))
            sent += 1
        except Exception as e:
            failed += 1
            # Frames sem mensagem, código-fonte ou variáveis locais (PII/códigos).
            error = str(e)[:300]
            frames = ' > '.join(f'{Path(frame.filename).name}:{frame.lineno}:{frame.name}'
                                for frame in traceback.extract_tb(e.__traceback__))
            log.warning('Falha na entrega %s (%s) frames=%s', r['id'], type(e).__name__, frames)
            backoff = timedelta(seconds=30 * (2 ** min(r['attempts'] - 1, 10)))
            attempts = r['attempts']
            try:
                defer = pid is None and email_quota.should_defer(r, e)
                if defer:   # devolve a tentativa e espera a cota liberar
                    attempts, backoff = r['attempts'] - 1, email_quota.RETRY_AFTER
                    error = f'{email_quota.DEFERRED_PREFIX}; nova tentativa em 1 h. {error}'[:300]
                with pool.connection() as conn:
                    # Recibo conhecido permite concluir sem reenviar, mesmo em SMTP.
                    # Se o banco continuar indisponível, o lease permanece recuperável.
                    conn.execute("""update notification_deliveries set status='failed', last_error=%s,
                        next_attempt_at=%s, provider_message_id=%s, sent_at=%s, attempts=%s
                        where id=%s and status='sending' and attempts=%s""",
                        (error, timeutil.now() + backoff, pid, accepted_at, attempts, r['id'], r['attempts']))
            except Exception:
                log.warning('Não foi possível persistir a falha da entrega %s; aguardando lease', r['id'])
    if sent:
        try:
            email_quota.alert_if_needed()
        except Exception as e:
            log.warning('Falha ao verificar a cota de e-mail (%s)', type(e).__name__)
    return {'sent': sent, 'failed': failed}
