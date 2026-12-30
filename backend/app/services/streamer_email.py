"""Card 499: e-mail de boas-vindas do streamer, com as regras da parceria e o pacote de artes em anexo."""
from __future__ import annotations

import html
import logging
import uuid

from ..config import settings
from ..core import timeutil
from ..core.db import audit_event, insert, one, tx
from ..core.errors import AppError, conflict, not_found
from . import email_quota, legal, streamer_arts, streamer_link, streamer_terms, streamers
from .email_provider import send_email
from .settings_store import get_settings

log = logging.getLogger('locaplay.streamer_email')
SUPPORT = 'suporte@timedefora.com.br'
EVENT = 'streamer_welcome'
WHY_PARTNER = 'porque há uma parceria cadastrada em seu nome no Time de Fora.'
WHY_APPLIED = 'porque se candidatou à parceria de streamer no Time de Fora.'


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


_RULES = [   # o prazo de liberação vem antes, de legal.streamer_payout_rule
    'Calculada sobre o preço cheio, antes do desconto do cupom.',
    'Desistência (ausência ou cancelamento com devolução total) não gera comissão.',
    'Com estorno ou reembolso parcial, diminui na mesma proporção do valor devolvido.',
    'Contestação ou estorno feito pelo meio de pagamento fica retido até a análise da equipe.',
    'Falha do console compensada ao cliente reduz a comissão na mesma proporção.',
    'O cupom não vale em console que seja seu.',
]


def _layout(title: str, content: str, *, why: str = WHY_PARTNER) -> str:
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
        f'Você recebeu este e-mail {why} '
        f'<a href="{site}/termos" style="color:#6525ad">Termos de uso</a> · '
        f'<a href="{site}/privacidade" style="color:#6525ad">Privacidade</a></td></tr></table>'
        '<!--[if mso]></td></tr></table><![endif]-->'
        '</td></tr></table></body></html>')


def _invite_block(code: str, same_email: bool = False) -> tuple[str, str]:
    """Texto e HTML do convite. Só a página do próprio site: o link do Stripe nunca vai por e-mail."""
    url = settings.frontend_url.rstrip('/') + streamer_link.PAGE
    account = ('Crie sua conta no site com este mesmo e-mail (ou entre na sua, se for o mesmo)' if same_email
               else 'Crie sua conta no site (ou entre na sua)')
    steps = f'{account}, abra {url} e digite o código. Ele vale por 7 dias e só pode ser usado uma vez. Não compartilhe.'
    text = f'Seu código de convite: {code}\n{steps}'
    block = ('<p style="margin:0 0 18px;padding:12px 14px;border:2px solid #6525ad;border-radius:12px;'
             'background-color:#f5effc;text-align:center">Seu código de convite<br>'
             f'<strong style="font-size:20px;letter-spacing:1px;word-break:break-all">{html.escape(code)}</strong><br>'
             f'<span style="font-size:14px">{html.escape(steps)}</span><br>'
             f'<a href="{html.escape(url)}" style="color:#6525ad;font-weight:bold">Inserir o código</a></p>')
    return text, block


def invite_message(name: str, code: str, *, owner: tuple[str, str] = ('', ''),
                   approved: bool = False) -> tuple[str, str, str]:
    """`owner`: bloco "quer alugar o seu console?" (vazio para quem já é proprietário). `approved`: veio de
    candidatura, e o código só vale para a conta deste mesmo e-mail."""
    text, block = _invite_block(code, approved)
    owner_text, owner_html = owner
    intro = 'Sua candidatura para parceria de streamer foi aprovada.' if approved else ''
    body = (f'<p style="margin:0 0 14px">Olá, <strong>{html.escape(name)}</strong>!</p>'
            + (f'<p style="margin:0 0 14px">{html.escape(intro)}</p>' if intro else '') + block + owner_html)
    subject = ('Sua candidatura foi aprovada: seu código de convite' if approved
               else 'Seu código de convite de streamer')
    plain = '\n\n'.join(p for p in (f'Olá, {name}!', intro, text, owner_text, 'Equipe Time de Fora') if p)
    return (subject, plain, _layout('Candidatura aprovada' if approved else 'Convite de streamer', body,
                                    why=WHY_APPLIED if approved else WHY_PARTNER))


def _owner_block(owner_authorized: bool) -> tuple[str, str]:
    """Quem também quer ser proprietário. Já autorizado no cadastro: sem botão, só o próximo passo."""
    if owner_authorized:
        note = ('Seu acesso de proprietário já foi liberado: os termos serão pedidos no primeiro acesso ao menu '
                'Cadastro.')
        return note, f'<p style="margin:0 0 18px">{html.escape(note)}</p>'
    url = settings.frontend_url.rstrip('/') + '/alugue-seu-console'
    ask = 'Quer também alugar o seu console e ganhar com ele? Conheça como funciona.'
    label = 'Tenho vontade de alugar'
    block = (f'<p style="margin:0 0 10px">{html.escape(ask)}</p><p style="margin:0 0 20px">'
             f'<a href="{html.escape(url)}" title="{label}: como funciona o aluguel de console" '
             'style="display:inline-block;padding:12px 16px;border:1px solid #6525ad;border-radius:8px;'
             'background-color:#6525ad;background-image:linear-gradient(#6525ad,#6525ad);color:#ffffff;'
             f'font-weight:bold;text-decoration:none">{label}</a></p>')
    return f'{ask}\n{label}: {url}', block


def message(streamer: dict, coupon: dict, payout_rule: str, invite_code: str | None = None,
            retention_rule: str = '') -> tuple[str, str, str]:
    code, discount, valid = _texts(coupon)
    start = coupon['valid_from']
    validity = ((f"a partir de {start.astimezone(timeutil.TZ):%d/%m/%Y}, " if start and start > timeutil.now() else '')
                + (valid[0].lower() + valid[1:] if valid else 'sem data de término definida'))
    name, commission = streamer['name'], _percent(streamer['commission_bps'])
    payment = (f"Pix, para a chave cadastrada (final {streamer['destination_masked'][-2:]})."
               if streamer['destination_masked'] else f'Pix. Ainda não temos sua chave: envie para {SUPPORT}.')
    required = ([f'Para receber é obrigatório ter a chave Pix no cadastro, também no repasse pelo Stripe. {retention_rule}']
                if retention_rule else [])
    rules = [payout_rule, *required, *_RULES]
    # Quem já é proprietário não recebe o convite para alugar nem o aviso de termos a aceitar.
    owner_text, owner_html = _owner_question(streamer)
    invite_text, invite_html = (_invite_block(invite_code, bool(streamer.get('invite_same_email')))
                                if invite_code else ('', ''))
    welcome = 'Boas-vindas à parceria com o Time de Fora. Obrigado por fazer parte do nosso time!'
    attached = 'Suas 5 artes de divulgação, já com o cupom, estão no arquivo ZIP em anexo.'
    wrong = f'Algo errado nestes dados? Escreva para {SUPPORT}.'
    text = '\n\n'.join([
        f'Olá, {name}!', welcome,
        '\n'.join([f'Seu cupom: {code}', f'Desconto para quem usar: {discount}',
                   f'Sua comissão: {commission} do preço cheio de cada venda com o cupom',
                   f'Validade do cupom: {validity}']),
        'Como você recebe:\n' + '\n'.join(f'- {rule}' for rule in rules),
        f'Forma de pagamento: {payment}', *([invite_text] if invite_text else []), *([owner_text] if owner_text else []), attached, wrong, 'Equipe Time de Fora', settings.frontend_url])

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
        + ''.join(f'<li style="margin:0 0 6px">{e(rule)}</li>' for rule in rules) + '</ul>'
        f'<p style="{box}"><strong>Forma de pagamento</strong><br>{e(payment)}</p>'
        + invite_html + owner_html +
        f'<p style="margin:0 0 18px">{e(attached)}</p>'
        f'<p style="{box}"><strong>Algo errado?</strong><br>Escreva para '
        f'<a href="mailto:{SUPPORT}" style="color:#6525ad">{SUPPORT}</a>.</p>')
    return ('Boas-vindas à parceria Time de Fora', text, _layout('Boas-vindas à parceria', content))


def _owner_question(streamer: dict) -> tuple[str, str]:
    """Quem já é proprietário (`is_owner`, ou conta informada sem autorização) não recebe o convite para alugar."""
    authorized = bool(streamer.get('owner_authorized'))
    if streamer.get('is_owner') or (streamer.get('owner_user_id') and not authorized):
        return '', ''
    return _owner_block(authorized)


def _already_owner(conn, user_ids: list) -> bool:
    ids = [i for i in user_ids if i]
    return bool(ids) and bool(one(conn, '''select 1 where exists (select 1 from role_assignments ra
            join roles r on r.id=ra.role_id and r.code='owner' where ra.user_id = any(%(ids)s) and ra.revoked_at is null)
        or exists (select 1 from consoles where owner_user_id = any(%(ids)s) and deleted_at is null)''', {'ids': ids}))


def _require_ready(conn, streamer: dict) -> None:
    """Card 601: cadastro vindo de candidatura só é convidado depois de ter comissão e cupom válido."""
    if not streamer.get('invite_same_email') or streamer['user_id']:
        return
    if streamer['commission_bps'] <= 0 or not streamers._summaries(conn, [streamer])[0]['has_active_coupon']:
        raise conflict('awaiting_commission_coupon',
                       'Defina a comissão (maior que zero) e cadastre um cupom válido antes de enviar o convite.')


def _check_quota(conn) -> None:
    if email_quota.sent_last_24h(conn) >= email_quota.NEAR_LIMIT:
        raise AppError(429, 'email_quota', 'O limite diário de e-mails está quase no fim. Tente mais tarde.')


def _deliver(streamer: dict, invite_id, subject: str, text: str, body: str, attachments=None) -> str | None:
    try:
        return send_email(streamer['email'], subject, text, body, attachments=attachments)
    except Exception as e:
        log.warning('Falha no e-mail do streamer %s (%s)', streamer['id'], type(e).__name__)
        if invite_id:
            streamer_link.discard_invite(invite_id)
        raise AppError(502, 'email_failed', 'Não foi possível enviar o e-mail agora. Confira o endereço e tente de novo.')


def _record(conn, provider_id, now) -> None:
    insert(conn, 'notification_deliveries', {
        'channel': 'email', 'event_code': EVENT, 'template_code': EVENT, 'dedupe_key': f'{EVENT}:{uuid.uuid4()}',
        'status': 'sent', 'attempts': 1, 'sent_at': now, 'provider_message_id': provider_id})


def _alert_quota() -> None:
    try:
        email_quota.alert_if_needed()
    except Exception as e:
        log.warning('Falha ao verificar a cota de e-mail (%s)', type(e).__name__)


def send(streamer_id, by_user) -> dict:
    """Boas-vindas, na hora (há anexo, então não passa pela fila); conta na cota diária da Brevo.
    Sem vínculo, leva um código de convite novo (os anteriores deixam de valer)."""
    with tx(by_user) as conn:
        streamer, coupon = _load(conn, streamer_id)
        if not streamer['email']:
            raise conflict('no_email', 'Cadastre o e-mail do streamer antes de enviar.')
        _require_ready(conn, streamer)
        _check_quota(conn)
        st = get_settings(conn)
        from . import payout_deadline
        terms = streamer_link.current_terms(conn)
        days = payout_deadline._accepted_days(terms['body'], owner=False) if payout_deadline.is_streamer_payout_terms(terms['body']) else 7
        if days is None:
            raise conflict('payout_terms_invalid', 'Revise o prazo no termo do streamer.')
        payout_rule = (legal.streamer_payout_rule({**st, 'payout_delay_days': days}) +
                       ' O prazo descrito no termo novo vale para novas vendas após o aceite; vendas anteriores mantêm o prazo original.')
        retention_rule = legal.streamer_retention_rule(
            {**st, 'streamer_retained_expiry_days': streamer_terms.effective_retention_days(conn)})
        invite_id, invite_code = (None, None) if streamer['user_id'] else streamer_link.prepare_invite(conn, streamer, by_user)
        streamer = {**streamer, 'is_owner': _already_owner(conn, [streamer['user_id'], streamer['owner_user_id']])}
    code, discount, valid = _texts(coupon)
    subject, text, body = message(streamer, coupon, payout_rule, invite_code, retention_rule)
    archive = streamer_arts.pack(code, discount, valid)
    provider_id = _deliver(streamer, invite_id, subject, text, body,
                           [(f'artes-{code.lower()}.zip', archive, 'application/zip')])
    now = timeutil.now()
    with tx(by_user) as conn:
        stale = bool(invite_id) and not streamer_link.activate_invite(conn, streamer['id'], invite_id)
        _record(conn, provider_id, now)
        # Só marca "Sim" se o endereço ainda for o que recebeu.
        conn.execute('update streamers set email_sent_at=%s, email_sent_by=%s where id=%s and email=%s',
                     (now, by_user, streamer['id'], streamer['email']))
        audit_event(conn, 'streamer.email_sent', 'streamers', streamer['id'], details={'coupon': code})
    _alert_quota()
    if stale:
        raise conflict('invite_outdated', 'O cadastro mudou durante o envio. Atualize e gere outro código.')
    return {'ok': True, 'email_sent_at': now}


def invite(streamer_id, by_user) -> dict:
    """Gera um código novo (invalida o anterior) e envia só o convite. O código não volta na resposta."""
    with tx(by_user) as conn:
        streamer = one(conn, 'select * from streamers where id=%s', (streamer_id,))
        if not streamer:
            raise not_found('Streamer não encontrado.')
        _require_ready(conn, streamer)
        _check_quota(conn)
        invite_id, invite_code = streamer_link.prepare_invite(conn, streamer, by_user)
        streamer = {**streamer, 'is_owner': _already_owner(conn, [streamer['user_id'], streamer['owner_user_id']])}
    provider_id = _deliver(streamer, invite_id, *invite_message(
        streamer['name'], invite_code, owner=_owner_question(streamer),
        approved=bool(streamer.get('invite_same_email'))))
    with tx(by_user) as conn:
        if not streamer_link.activate_invite(conn, streamer['id'], invite_id):
            raise conflict('invite_outdated', 'O cadastro mudou durante o envio. Atualize e gere outro código.')
        _record(conn, provider_id, timeutil.now())
    _alert_quota()
    return {'ok': True}
