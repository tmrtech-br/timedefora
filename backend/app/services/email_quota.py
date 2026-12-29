"""Cota diária do SMTP da Brevo (plano Free: 300 e-mails/dia).

Contamos os nossos próprios envios (notification_deliveries.sent_at), sem chave de API. A janela é móvel, de 24 h:
a hora em que a Brevo zera a cota não está confirmada em documentação oficial, e a janela móvel nunca conta menos
que o "dia" dela, qualquer que seja o fuso. Envios feitos fora deste sistema (painel/campanhas da Brevo) não entram.
"""
import html
import logging
import re
from datetime import timedelta

from psycopg.types.json import Jsonb

from ..config import settings
from ..core import timeutil
from ..core.db import tx
from .email_provider import EmailSendError, send_email

log = logging.getLogger('locaplay.email_quota')

DAILY_LIMIT = 300
ALERT_ABOVE = 240          # 80% do limite
WINDOW = timedelta(hours=24)
ALERT_KEY = '_brevo_quota_alert_at'

NEAR_LIMIT = 290           # perto do teto (a Brevo pode contar um pouco mais que nós)
# 5xx que um servidor usa para "excedeu o limite". Os demais (550/553 endereço, 535 autenticação...) são permanentes.
LIMIT_CODES = {552, 554}
ALERT_RETRY = timedelta(hours=1)
ADDRESS = re.compile(r'[^@\s<>,;"]+@[^@\s<>,;"]+\.[^@\s<>,;"]+')
TEMPORARY_CODES = {421, 450, 451, 452}
RETRY_AFTER = timedelta(hours=1)
DEFER_FOR = timedelta(hours=24)
DEFERRED_PREFIX = 'Limite diário da Brevo ou falha temporária'   # início do last_error de quem foi adiado
# Perdem o sentido (ou o código expira) em minutos: seguem o backoff normal em vez de gastar cota no dia seguinte.
URGENT_EVENTS = {'verify_email', 'email_change', 'password_reset', 'payout_destination_confirmation', 'stripe_onboarding_code',
                 'turn_ready', 'turn_soon_1', 'turn_soon_5', 'turn_soon_10', 'turn_soon_15'}


def sent_last_24h(conn) -> int:
    return conn.execute('select count(*) as n from notification_deliveries where sent_at > %s',
                        (timeutil.now() - WINDOW,)).fetchone()['n']


def should_defer(delivery: dict, error: Exception) -> bool:
    """Só recusa temporária ou de limite: ela não pode esgotar as tentativas (5 em ~15 min) e perder o e-mail.
    Erro permanente, falha de conexão e template ausente seguem o backoff normal."""
    if settings.email_provider != 'smtp' or not isinstance(error, EmailSendError):
        return False
    if delivery['event_code'] in URGENT_EVENTS or timeutil.now() - delivery['created_at'] >= DEFER_FOR:
        return False
    if error.smtp_code in TEMPORARY_CODES:
        return True
    if error.recipient_refused or error.smtp_code not in LIMIT_CODES:
        return False
    with tx() as conn:
        return sent_last_24h(conn) >= NEAR_LIMIT


def _recipient(conn) -> str | None:
    if settings.alert_email:
        if ADDRESS.fullmatch(settings.alert_email):
            return settings.alert_email
        log.warning('ALERT_EMAIL inválido; aviso de cota vai para o superadmin')
    row = conn.execute("""select u.email from users u join role_assignments ra on ra.user_id=u.id and ra.revoked_at is null
                          join roles ro on ro.id=ra.role_id
                          where ro.code='superadmin' and u.status='active' and u.deleted_at is null
                          order by u.created_at, u.id limit 1""").fetchone()
    return row['email'] if row else None


def alert_if_needed() -> None:
    """No máximo um aviso a cada 24 h: o próprio aviso consome a cota. Falha no aviso é repetida após 1 h."""
    if settings.email_provider != 'smtp':
        return
    now = timeutil.now()
    with tx() as conn:
        used = sent_last_24h(conn)
        if used <= ALERT_ABOVE:
            return
        to = _recipient(conn)
        if not to:
            log.warning('Uso de e-mail acima de 80%% (%s) e sem destinatário de alerta', used)
            return
        # Reserva atômica: dois processos não mandam o mesmo aviso.
        claimed = conn.execute(
            """insert into global_settings(key, value) values (%s,%s)
               on conflict (key) do update set value=excluded.value
               where (global_settings.value #>> '{}')::timestamptz <= %s returning key""",
            (ALERT_KEY, Jsonb(now.isoformat()), now - WINDOW)).fetchone()
    if not claimed:
        return
    subject = f'Time de Fora: e-mails em {used} de {DAILY_LIMIT} (Brevo)'
    text = (f'O site enviou {used} e-mails nas últimas 24 horas. O plano Free da Brevo permite {DAILY_LIMIT} por dia.\n'
            'Acima do limite, códigos de cadastro e avisos podem atrasar ou não chegar. '
            'Confira o consumo no painel da Brevo.\nPróximo aviso, se continuar alto, só daqui a 24 horas.')
    try:
        send_email(to, subject, text, '<p>' + html.escape(text).replace('\n', '<br>') + '</p>')
    except Exception as e:
        log.warning('Falha ao enviar o alerta de cota de e-mail (%s)', type(e).__name__)
        with tx() as conn:
            conn.execute('update global_settings set value=%s where key=%s and value=%s',
                         (Jsonb((now - WINDOW + ALERT_RETRY).isoformat()), ALERT_KEY, Jsonb(now.isoformat())))
