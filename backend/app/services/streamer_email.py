"""Card 499: e-mail de boas-vindas do streamer, com as regras da parceria e o pacote de artes em anexo."""
from __future__ import annotations

import html
import logging
import uuid

from ..config import settings
from ..core import timeutil
from ..core.db import audit_event, insert, one, tx
from ..core.errors import AppError, conflict, not_found
from . import email_quota, streamer_arts, streamers
from .email_provider import send_email

log = logging.getLogger('locaplay.streamer_email')
SUPPORT = 'suporte@timedefora.com.br'
EVENT = 'streamer_welcome'


def _percent(bps: int) -> str:
    return f'{bps / 100:g}'.replace('.', ',') + '%'


def _load(conn, streamer_id) -> tuple[dict, dict]:
    """Streamer e o cupom que vale hoje (ou que começa a valer). Sem cupom utilizável não há o que divulgar."""
    row = one(conn, 'select * from streamers where id=%s', (streamer_id,))
    if not row:
        raise not_found('Streamer não encontrado.')
    summary = streamers._summaries(conn, [row])[0]
    if not summary['has_active_coupon']:
        raise conflict('no_active_coupon', 'O streamer precisa estar ativo e ter um cupom válido.')
    return row, one(conn, 'select * from coupons where streamer_id=%s and active', (row['id'],))


def _texts(coupon: dict) -> tuple[str, str, str]:
    discount = (f"{coupon['discount_value']}% de desconto" if coupon['discount_type'] == 'percent'
                else f"{timeutil.money(coupon['discount_value'])} de desconto")
    until = coupon['valid_until']
    valid = f"Válido até {until.astimezone(timeutil.TZ):%d/%m/%Y}" if until else ''
    return coupon['code'], discount, valid


def art_texts(conn, streamer_id) -> tuple[str, str, str]:
    return _texts(_load(conn, streamer_id)[1])


_RULES = [
    'Liberada 24 horas depois de a sessão ser concluída sem problema.',
    'Calculada sobre o preço cheio, antes do desconto do cupom.',
    'Desistência (ausência ou cancelamento com devolução total) não gera comissão.',
    'Com estorno ou reembolso parcial, diminui na mesma proporção do valor devolvido.',
    'Contestação ou estorno feito pelo meio de pagamento fica retido até a análise da equipe.',
    'Falha do console compensada ao cliente reduz a comissão na mesma proporção.',
    'O cupom não vale em console que seja seu.',
]


def _layout(title: str, content: str) -> str:
    """Mesma moldura dos demais e-mails transacionais (cartão claro, cabeçalho roxo), com logo e rodapé.
    Tabelas e CSS inline; "light only" e fundos em degradê mantêm a leitura no modo escuro."""
    site = html.escape(settings.frontend_url.rstrip('/'))
    light = 'background-color:{0};background-image:linear-gradient({0},{0})'
    return (
        '<!doctype html><html lang="pt-BR" style="color-scheme:light only"><head><meta charset="utf-8">'
        '<meta name="color-scheme" content="light only"><meta name="supported-color-schemes" content="light only">'
        '<meta name="viewport" content="width=device-width,initial-scale=1"></head>'
        f'<body style="margin:0;padding:0;{light.format("#f1edf9")};color:#23163c;font-family:Arial,Helvetica,sans-serif">'
        f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="{light.format("#f1edf9")}">'
        '<tr><td align="center" style="padding:24px 12px">'
        '<!--[if mso]><table role="presentation" width="600" cellspacing="0" cellpadding="0"><tr><td><![endif]-->'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" '
        f'style="max-width:600px;{light.format("#fff")};border:1px solid #dfd5f1;border-radius:20px;border-collapse:separate">'
        '<tr><td bgcolor="#22123d" style="padding:26px;border-radius:19px 19px 0 0;background-color:#22123d;'
        'background-image:linear-gradient(120deg,#22123d 15%,#50248b 100%);color:#ffffff">'
        '<table role="presentation" cellspacing="0" cellpadding="0"><tr>'
        f'<td style="padding-right:10px"><img src="{site}/logo.png" width="40" height="40" alt="" style="display:block;border:0;border-radius:8px"></td>'
        '<td style="color:#e7c7ff;font-size:14px;font-weight:bold;letter-spacing:1px">TIME DE FORA</td></tr></table>'
        f'<h1 style="margin:16px 0 0;font-size:26px;line-height:1.2;color:#ffffff">{title}</h1></td></tr>'
        '<tr><td style="padding:24px 26px;color:#23163c;font-size:16px;line-height:1.6;overflow-wrap:anywhere">'
        f'{content}'
        f'<a href="{site}" style="display:inline-block;padding:12px 16px;border:1px solid #6525ad;border-radius:8px;'
        f'{light.format("#6525ad")};color:#ffffff;font-weight:bold;text-decoration:none">Abrir o Time de Fora</a></td></tr>'
        '<tr><td style="padding:16px 26px;border-top:1px solid #efe7f9;color:#58436e;font-size:13px;line-height:1.5">'
        f'Equipe Time de Fora · <a href="mailto:{SUPPORT}" style="color:#6525ad">{SUPPORT}</a><br>'
        'Você recebeu este e-mail porque há uma parceria cadastrada em seu nome no Time de Fora. '
        f'<a href="{site}/termos" style="color:#6525ad">Termos de uso</a> · '
        f'<a href="{site}/privacidade" style="color:#6525ad">Privacidade</a></td></tr></table>'
        '<!--[if mso]></td></tr></table><![endif]-->'
        '</td></tr></table></body></html>')


def message(streamer: dict, coupon: dict) -> tuple[str, str, str]:
    code, discount, valid = _texts(coupon)
    start = coupon['valid_from']
    validity = ((f"a partir de {start.astimezone(timeutil.TZ):%d/%m/%Y}, " if start and start > timeutil.now() else '')
                + (valid[0].lower() + valid[1:] if valid else 'sem data de término definida'))
    name, commission = streamer['name'], _percent(streamer['commission_bps'])
    payment = (f"Pix, para a chave cadastrada (final {streamer['destination_masked'][-2:]})."
               if streamer['destination_masked'] else f'Pix. Ainda não temos sua chave: envie para {SUPPORT}.')
    welcome = 'Boas-vindas à parceria com o Time de Fora. Obrigado por fazer parte do nosso time!'
    attached = 'Suas 5 artes de divulgação, já com o cupom, estão no arquivo ZIP em anexo.'
    wrong = f'Algo errado nestes dados? Escreva para {SUPPORT}.'
    text = '\n\n'.join([
        f'Olá, {name}!', welcome,
        '\n'.join([f'Seu cupom: {code}', f'Desconto para quem usar: {discount}',
                   f'Sua comissão: {commission} do preço cheio de cada venda com o cupom',
                   f'Validade do cupom: {validity}']),
        'Como você recebe:\n' + '\n'.join(f'- {rule}' for rule in _RULES),
        f'Forma de pagamento: {payment}', attached, wrong, 'Equipe Time de Fora', settings.frontend_url])

    e = html.escape
    box = 'margin:0 0 18px;padding:12px 14px;border-left:3px solid #ad76e7;background-color:#f5effc'
    content = (
        f'<p style="margin:0 0 14px">Olá, <strong>{e(name)}</strong>!</p><p style="margin:0 0 18px">{e(welcome)}</p>'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="margin:0 0 20px;'
        'background-color:#f5effc;border:2px dashed #6525ad;border-radius:14px;border-collapse:separate">'
        '<tr><td align="center" style="padding:18px 12px">'
        '<div style="font-size:13px;letter-spacing:1px;color:#58436e">SEU CUPOM</div>'
        f'<div style="font-size:32px;font-weight:bold;letter-spacing:2px;color:#22123d;word-break:break-all">{e(code)}</div>'
        f'<div style="font-size:20px;font-weight:bold;color:#6525ad">{e(discount)}</div>'
        f'<div style="font-size:14px;color:#58436e">Validade: {e(validity)}</div>'
        f'<div style="margin-top:10px;font-size:15px">Sua comissão: <strong>{e(commission)}</strong> do preço cheio de cada venda</div>'
        '</td></tr></table>'
        '<h2 style="margin:0 0 8px;font-size:18px;color:#22123d">Como você recebe</h2>'
        '<ul style="margin:0 0 18px;padding-left:20px">'
        + ''.join(f'<li style="margin:0 0 6px">{e(rule)}</li>' for rule in _RULES) + '</ul>'
        f'<p style="{box}"><strong>Forma de pagamento</strong><br>{e(payment)}</p>'
        f'<p style="margin:0 0 18px">{e(attached)}</p>'
        f'<p style="{box}"><strong>Algo errado?</strong><br>Escreva para '
        f'<a href="mailto:{SUPPORT}" style="color:#6525ad">{SUPPORT}</a>.</p>')
    return ('Boas-vindas à parceria Time de Fora', text, _layout('Boas-vindas à parceria', content))


def send(streamer_id, by_user) -> dict:
    """Envio na hora (há anexo, então não passa pela fila); conta na cota diária da Brevo."""
    with tx() as conn:
        streamer, coupon = _load(conn, streamer_id)
        if not streamer['email']:
            raise conflict('no_email', 'Cadastre o e-mail do streamer antes de enviar.')
        if email_quota.sent_last_24h(conn) >= email_quota.NEAR_LIMIT:
            raise AppError(429, 'email_quota', 'O limite diário de e-mails está quase no fim. Tente mais tarde.')
    code, discount, valid = _texts(coupon)
    subject, text, body = message(streamer, coupon)
    archive = streamer_arts.pack(code, discount, valid)
    try:
        provider_id = send_email(streamer['email'], subject, text, body,
                                 attachments=[(f'artes-{code.lower()}.zip', archive, 'application/zip')])
    except Exception as e:
        log.warning('Falha no e-mail de boas-vindas do streamer %s (%s)', streamer['id'], type(e).__name__)
        raise AppError(502, 'email_failed', 'Não foi possível enviar o e-mail agora. Confira o endereço e tente de novo.')
    now = timeutil.now()
    with tx(by_user) as conn:
        insert(conn, 'notification_deliveries', {
            'channel': 'email', 'event_code': EVENT, 'template_code': EVENT, 'dedupe_key': f'{EVENT}:{uuid.uuid4()}',
            'status': 'sent', 'attempts': 1, 'sent_at': now, 'provider_message_id': provider_id})
        # Só marca "Sim" se o endereço ainda for o que recebeu.
        conn.execute('update streamers set email_sent_at=%s, email_sent_by=%s where id=%s and email=%s',
                     (now, by_user, streamer['id'], streamer['email']))
        audit_event(conn, 'streamer.email_sent', 'streamers', streamer['id'], details={'coupon': code})
    try:
        email_quota.alert_if_needed()
    except Exception as e:
        log.warning('Falha ao verificar a cota de e-mail (%s)', type(e).__name__)
    return {'ok': True, 'email_sent_at': now}
