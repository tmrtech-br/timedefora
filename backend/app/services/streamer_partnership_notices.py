"""Card 666 pacote 2: avisos da parceria ao streamer, no portal e por e-mail.

Tudo nasce desligado. `streamer_partnership_notices_enabled` liga os avisos e o quadro no portal;
`streamer_exit_request_enabled` abre o pedido de saída (termo 11.2, aviso e novo aceite precisam estar prontos).

Encerramento com aviso: o portal vale na hora do registro e o e-mail quando sai; a data do e-mail é recalculada no
momento do envio e o envio que desiste é refeito no dia seguinte. A idempotência é a chave de cada aviso.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from psycopg.types.json import Jsonb

from ..config import settings
from ..core import timeutil
from ..core.db import all_, isolated_savepoint, one, tx
from .settings_store import get_settings
from .streamer_review_deadline import BRASILIA

log = logging.getLogger('locaplay.streamer_partnership_notices')

PREFIX = 'streamer_partnership_'
PAUSED = PREFIX + 'paused'
PAUSE_ENDING = PREFIX + 'pause_ending'
RESUMED = PREFIX + 'resumed'
END_NOTICE = PREFIX + 'end_notice'
END_NOTICE_UNLINKED = PREFIX + 'end_notice_unlinked'     # sem conta não há portal nem data
EXIT_NOTICE = PREFIX + 'exit_notice'
CANCELLED = PREFIX + 'cancelled'
ENDED_NOW = PREFIX + 'ended_now'
ENDED = PREFIX + 'ended'
DATE_SET = PREFIX + 'date_set'
STAFF_PAUSE_ENDING = PREFIX + 'staff_pause_ending'
STAFF_RETURN_HELD = PREFIX + 'staff_return_held'
PAUSE_WARNING_DAYS = 5

_KEEPS = ('Comissões de vendas anteriores continuam suas e são pagas nas regras de sempre. '
          'O histórico e os repasses continuam no portal.')
# código: (assunto e título, parágrafos do e-mail e do portal)
_TEXTS = {
    PAUSED: ('Sua parceria foi pausada', [
        'A partir de agora o cupom {cupom} não é aceito nas compras. Motivo: {motivo}',
        'A pausa dura no máximo 30 dias, até {data}. Até lá a parceria volta ou é encerrada com aviso de 7 dias úteis.',
        _KEEPS]),
    PAUSE_ENDING: ('Sua pausa termina até {data}', [
        'Sua parceria está pausada e a pausa chega ao limite de 30 dias.',
        'Até {data} a parceria volta a ficar ativa ou é encerrada com aviso de 7 dias úteis.']),
    RESUMED: ('Sua parceria voltou', [
        'A pausa terminou e sua parceria está ativa de novo. O cupom {cupom} volta a ser aceito.']),
    END_NOTICE: ('Aviso de encerramento da parceria', [
        'A parceria de divulgação será encerrada em 7 dias úteis, contados deste e-mail.',
        'Último dia da parceria: {data}, 23:59 (Brasília). Motivo: {motivo}',
        'O cupom {cupom} {situacao}.',
        'Se você viu o aviso no portal antes, vale esta data.', _KEEPS]),
    END_NOTICE_UNLINKED: ('Aviso de encerramento da parceria', [
        'A parceria de divulgação será encerrada com aviso de 7 dias úteis. Motivo: {motivo}',
        'A data ainda não está definida: o prazo só começa quando o aviso também aparece no portal, com a conta '
        'vinculada a este cadastro. Avisaremos a data por e-mail.',
        'O cupom {cupom} {situacao}.', _KEEPS]),
    EXIT_NOTICE: ('Recebemos seu pedido de saída', [
        'Sua parceria termina em {data}, 23:59 (Brasília).', 'O cupom {cupom} {situacao}.',
        'Mudou de ideia? Cancele o pedido no portal antes dessa data.', _KEEPS]),
    CANCELLED: ('Encerramento cancelado', [
        'O encerramento da sua parceria foi cancelado. O cupom {cupom} {situacao}.']),
    ENDED_NOW: ('Sua parceria foi encerrada', [
        'A parceria foi encerrada agora e o cupom {cupom} foi desativado. Motivo: {motivo}', _KEEPS,
        'Se não concordar, abra um chamado em Suporte.']),
    ENDED: ('Sua parceria foi encerrada', [
        'Terminou o prazo avisado e o cupom {cupom} foi desativado.', _KEEPS, 'Mantenha a chave Pix em dia.']),
    DATE_SET: ('Data do encerramento definida', [
        'O último dia da parceria foi definido: {data}, 23:59 (Brasília).']),
    STAFF_PAUSE_ENDING: ('Pausa de streamer perto do fim', [
        '{detalhe}: a pausa termina até {data}. Sem decisão, a parceria volta sozinha.']),
    STAFF_RETURN_HELD: ('Parceria de streamer não voltou da pausa', [
        '{detalhe}: confira o recebimento antes de reativar.']),
}
# No portal o aviso de encerramento ainda não promete data: ela vale só depois do envio do e-mail.
_PORTAL = {
    END_NOTICE: ('Sua parceria vai ser encerrada', [
        'Motivo: {motivo}', 'O último dia do cupom aparece no portal depois que o e-mail do aviso sair.', _KEEPS]),
}


def template(code: str, channel: str) -> dict | None:
    from . import notifications
    found = (_PORTAL.get(code) if channel == 'in_app' else None) or _TEXTS.get(code)
    if not found:
        return None
    return notifications._paragraph_notice(found[0], found[1], 'Abrir o portal')


def flags(stored: dict) -> tuple[bool, bool]:
    """(avisos, pedido de saída). Só o booleano `true` liga, e a saída depende dos avisos."""
    on = stored.get('streamer_partnership_notices_enabled') is True
    return on, on and stored.get('streamer_exit_request_enabled') is True


def current(conn) -> tuple[bool, bool]:
    return flags(get_settings(conn))


def coupon_state(status: str) -> str:
    return 'segue pausado' if status == 'paused' else 'continua ativo'


def _until_end(streamer: dict, row: dict) -> str:
    """O que acontece com o cupom até o último dia."""
    if row['from_pause']:
        return 'volta a ser aceito quando o prazo do aviso começar a contar'
    return 'segue pausado' if streamer['status'] == 'paused' else 'vale até lá'


def day(value) -> str:
    if isinstance(value, datetime):
        value = value.astimezone(BRASILIA).date()
    return f'{value:%d/%m/%Y}' if value else 'a definir'


def dated(payload: dict, row: dict, sent_at: datetime) -> dict:
    """Data que o e-mail promete: 7 dias úteis do que ocorrer por último. Sem portal ainda não há data."""
    from . import streamer_partnership as partnership
    return {**payload, 'data': day(partnership.notice_date(row['portal_notice_at'], sent_at))}


def gave_up(delivery: dict | None) -> bool:
    """O envio não vai mais acontecer sozinho e pode ser refeito sem risco de duplicar."""
    if not delivery or delivery['status'] == 'skipped':
        return True
    return (delivery['status'] == 'failed' and delivery['attempts'] >= delivery['max_attempts']
            and not delivery['sent_at'] and not delivery['provider_message_id'])


def _coupon(conn, streamer_id) -> str:
    row = one(conn, 'select code from coupons where streamer_id=%s order by active desc, created_at desc limit 1',
              (streamer_id,))
    return row['code'] if row else ''


def _queue(conn, streamer: dict, code: str, variables: dict, key: str, *, email_key: str | None = None,
           email: bool = True, email_template: str | None = None) -> tuple:
    """Enfileira o aviso. Devolve (id do e-mail ou None, se o aviso está no portal)."""
    from . import notifications
    user_id = streamer['user_id']
    if user_id and not one(conn, "select 1 from users where id=%s and status<>'deleted'", (user_id,)):
        return None, False
    base = {'nome_usuario': streamer['name'], 'cupom': _coupon(conn, streamer['id']),
            'site': settings.frontend_url, 'link': settings.frontend_url.rstrip('/') + '/streamer', **variables}
    delivery = None
    address = (streamer['email'] or '').strip()
    if email and address:
        dedupe = email_key or key + ':email'
        conn.execute("""insert into notification_deliveries(user_id,channel,event_code,template_code,dedupe_key,
            to_address,payload,next_attempt_at) values (%s,'email',%s,%s,%s,%s,%s,%s)
            on conflict (dedupe_key) do nothing""",
            (user_id, code, email_template or code, dedupe, address, Jsonb(base), timeutil.now()))
        delivery = one(conn, 'select id from notification_deliveries where dedupe_key=%s', (dedupe,))['id']
    if not user_id:
        return delivery, False
    text = template(code, 'in_app')
    conn.execute("""insert into notifications(user_id,event_code,title,body,link,dedupe_key)
        values (%s,%s,%s,%s,%s,%s) on conflict (dedupe_key) do nothing""",
        (user_id, code, notifications.render(text['subject'], base, False),
         notifications.render(text['body_text'], base, False), '/streamer', f'{key}:in_app:{user_id}'))
    return delivery, True


def _staff(conn, code: str, variables: dict, key: str) -> None:
    from . import notifications
    for user in all_(conn, """select distinct u.id from users u
            join role_assignments ra on ra.user_id=u.id and ra.revoked_at is null
            join roles r on r.id=ra.role_id and r.code='superadmin'
            where u.status='active' and u.deleted_at is null"""):
        notifications.notify(conn, str(user['id']), code, variables, dedupe=f"{key}:{user['id']}",
                             link='/admin/streamers')


def return_held(conn, streamer: dict) -> None:
    """Só para a equipe, com os avisos ao streamer ligados ou não."""
    _staff(conn, STAFF_RETURN_HELD, {'detalhe': streamer['name']},
           f"streamer-return-held:{streamer['id']}:{timeutil.now().date()}")


def pause_ending_staff(conn, streamer: dict, until, key: str) -> None:
    _staff(conn, STAFF_PAUSE_ENDING, {'detalhe': streamer['name'], 'data': day(until)}, key)


def _exit_notice(conn, streamer: dict, row: dict) -> None:
    """Confirmação do pedido de saída; o envio que desistiu é refeito, como no encerramento."""
    from . import streamer_partnership as partnership
    key = f"{PREFIX}exit:{streamer['id']}:{row['exit_requested_at'].isoformat()}"
    previous = row['email_delivery_id'] and one(conn, 'select * from notification_deliveries where id=%s',
                                                (row['email_delivery_id'],))
    resend = bool(row['email_delivery_id']) and gave_up(previous)
    delivery, _ = _queue(conn, streamer, EXIT_NOTICE,
                         {'data': day(row['effective_date']), 'situacao': _until_end(streamer, row)}, key,
                         email_key=f'{key}:email:{timeutil.now().date()}' if resend else None)
    if delivery:
        partnership.attach_notice_email(conn, streamer['id'], delivery)


def _end_notice(conn, streamer: dict, row: dict) -> None:
    """Encerramento decidido pela plataforma e ainda sem data: portal, e-mail e o que falta de cada um."""
    from . import streamer_partnership as partnership
    key = f"{PREFIX}end:{streamer['id']}:{row['exit_requested_at'].isoformat()}"
    reason = one(conn, """select public_reason from streamer_partnership_events
        where streamer_id=%s and event='termination_requested' order by occurred_at desc, id limit 1""",
                 (streamer['id'],))
    previous = row['email_delivery_id'] and one(conn, 'select * from notification_deliveries where id=%s',
                                                (row['email_delivery_id'],))
    resend = bool(row['email_delivery_id']) and gave_up(previous)
    portal_at = row['portal_notice_at'] or (timeutil.now() if streamer['user_id'] else None)
    variables = dated({'motivo': reason['public_reason'], 'situacao': _until_end(streamer, row)},
                      {'portal_notice_at': portal_at}, timeutil.now())
    delivery, portal = _queue(conn, streamer, END_NOTICE, variables, key,
                              email=resend or not row['email_delivery_id'],
                              email_key=f'{key}:email:{timeutil.now().date()}' if resend else None,
                              email_template=None if streamer['user_id'] else END_NOTICE_UNLINKED)
    if portal:
        partnership.mark_portal_notice(conn, streamer['id'])
    if delivery:
        partnership.attach_notice_email(conn, streamer['id'], delivery)


def announce(conn, streamer_id, event_id, event: str, role: str, reason: str) -> None:
    """Chamado junto do evento gravado. Falha no aviso não desfaz a pausa nem o encerramento."""
    if not current(conn)[0]:
        return
    try:
        with isolated_savepoint(conn):
            _announce(conn, streamer_id, event_id, event, role, reason)
    except Exception as exc:
        log.warning('Falha ao enfileirar aviso da parceria %s (%s)', event_id, type(exc).__name__)


def _announce(conn, streamer_id, event_id, event: str, role: str, reason: str) -> None:
    streamer = one(conn, 'select * from streamers where id=%s', (streamer_id,))
    row = one(conn, 'select * from streamer_partnerships where streamer_id=%s', (streamer_id,))
    key = f'{PREFIX}event:{event_id}'
    if event == 'termination_requested':
        _end_notice(conn, streamer, row)
    elif event == 'paused':
        _queue(conn, streamer, PAUSED, {'motivo': reason, 'data': day(row['pause_until'])}, key)
    elif event in ('resumed', 'pause_expired'):
        _queue(conn, streamer, RESUMED, {}, key)
    elif event == 'exit_requested':
        _exit_notice(conn, streamer, row)
    elif event in ('exit_cancelled', 'termination_cancelled'):
        _queue(conn, streamer, CANCELLED, {'situacao': coupon_state(streamer['status'])}, key)
    elif event == 'ended':
        _queue(conn, streamer, ENDED if role == 'system' else ENDED_NOW, {'motivo': reason}, key)
    elif event == 'notice_scheduled':
        # O e-mail do aviso já levou a data, salvo o que saiu antes de existir conta vinculada.
        undated = one(conn, 'select 1 from notification_deliveries where id=%s and template_code=%s',
                      (row['email_delivery_id'], END_NOTICE_UNLINKED))
        _queue(conn, streamer, DATE_SET, {'data': day(row['effective_date'])}, key, email=bool(undated))


def refresh_email(conn, delivery: dict) -> dict | None:
    """Na hora do envio: data atual no texto. `None` descarta um aviso que já não vale."""
    row = one(conn, """select * from streamer_partnerships
        where email_delivery_id=%s and state='exit_requested'""", (delivery['id'],))
    if not row:
        return None
    payload = dated(delivery['payload'], row, timeutil.now())
    conn.execute('update notification_deliveries set payload=%s where id=%s', (Jsonb(payload), delivery['id']))
    return payload


def sweep(limit: int = 100) -> int:
    """Aviso de encerramento que ficou faltando ou desistiu, e pausa perto do fim."""
    from . import streamers
    with tx() as conn:
        if not current(conn)[0]:
            return 0
        now = timeutil.now()
        ids = [r['streamer_id'] for r in all_(conn, """select p.streamer_id from streamer_partnerships p
            left join notification_deliveries d on d.id=p.email_delivery_id
            where (p.state='exit_requested' and p.exit_origin='platform' and
                   (p.portal_notice_at is null or p.email_delivery_id is null or d.id is null or d.status='skipped'
                    or (d.status='failed' and d.attempts>=d.max_attempts)))
               or (p.state='exit_scheduled' and p.exit_origin='streamer' and d.status='failed'
                   and d.attempts>=d.max_attempts)
               or (p.state<>'ended' and p.pause_until>%(now)s and p.pause_until<=%(warn)s)
            order by p.updated_at, p.streamer_id limit %(limit)s""",
            {'now': now, 'warn': now + timedelta(days=PAUSE_WARNING_DAYS), 'limit': limit})]
    done = 0
    for streamer_id in ids:
        try:
            with tx() as conn:   # vai para o fim da fila mesmo sem solução, para não prender os demais
                conn.execute('update streamer_partnerships set updated_at=%s where streamer_id=%s',
                             (timeutil.now(), streamer_id))
            with tx() as conn:
                streamer = streamers._lock(conn, streamer_id)
                row = one(conn, 'select * from streamer_partnerships where streamer_id=%s for update', (streamer_id,))
                if row['state'] == 'exit_requested' and row['exit_origin'] == 'platform':
                    _end_notice(conn, streamer, row)
                elif row['state'] == 'exit_scheduled' and row['exit_origin'] == 'streamer' and row['email_delivery_id']:
                    _exit_notice(conn, streamer, row)
                until = row['pause_until']
                if row['state'] != 'ended' and until and now < until <= now + timedelta(days=PAUSE_WARNING_DAYS):
                    key = f"{PREFIX}pause_ending:{streamer_id}:{row['paused_at'].isoformat()}"
                    _queue(conn, streamer, PAUSE_ENDING, {'data': day(until)}, key)
                    pause_ending_staff(conn, streamer, until, key)
            done += 1
        except Exception as exc:
            log.warning('Falha nos avisos da parceria %s (%s)', streamer_id, type(exc).__name__)
    return done
