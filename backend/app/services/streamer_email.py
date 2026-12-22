"""Card 499: e-mail de boas-vindas do streamer, com as regras da parceria e o pacote de artes em anexo."""
from __future__ import annotations

import html
import logging
import uuid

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


def message(streamer: dict, coupon: dict) -> tuple[str, str, str]:
    code, discount, valid = _texts(coupon)
    start = coupon['valid_from']
    validity = ((f"a partir de {start.astimezone(timeutil.TZ):%d/%m/%Y}, " if start and start > timeutil.now() else '')
                + (valid[0].lower() + valid[1:] if valid else 'sem data de término definida'))
    blocks = [
        f"Olá, {streamer['name']}!",
        'Boas-vindas à parceria com o Time de Fora. Obrigado por fazer parte do nosso time!',
        ['Seu cupom: ' + code,
         'Desconto para quem usar: ' + discount,
         'Sua comissão: ' + _percent(streamer['commission_bps']) + ' do preço cheio de cada venda com o cupom',
         'Validade do cupom: ' + validity],
        'Como você recebe:',
        ['A comissão é liberada 24 horas depois de a sessão ser concluída sem problema.',
         'Ela é calculada sobre o preço cheio, antes do desconto do cupom.',
         'Desistência (ausência ou cancelamento com devolução total) não gera comissão.',
         'Com estorno ou reembolso parcial, a comissão diminui na mesma proporção do valor devolvido.',
         'Contestação ou estorno feito pelo meio de pagamento fica retido até a análise da equipe.',
         'Falha do console compensada ao cliente também reduz a comissão na mesma proporção.',
         'O cupom não vale em console que seja seu.'],
        f"Forma de pagamento: Pix, para a chave cadastrada (final {streamer['destination_masked'][-2:]})."
        if streamer['destination_masked'] else
        f'Forma de pagamento: Pix. Ainda não temos sua chave: envie para {SUPPORT}.',
        'Suas artes de divulgação, já com o cupom, estão em anexo.',
        f'Se algo estiver errado nestes dados, escreva para {SUPPORT}.',
        'Equipe Time de Fora',
    ]
    text = '\n\n'.join('\n'.join(f'- {i}' for i in b) if isinstance(b, list) else b for b in blocks)
    body = ''.join('<ul>' + ''.join(f'<li>{html.escape(i)}</li>' for i in b) + '</ul>' if isinstance(b, list)
                   else f'<p>{html.escape(b)}</p>' for b in blocks)
    return ('Boas-vindas à parceria Time de Fora', text,
            f'<!doctype html><html lang="pt-BR"><body style="font-family:Arial,Helvetica,sans-serif;'
            f'color:#23163c;line-height:1.6">{body}</body></html>')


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
