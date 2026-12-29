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
ESSENTIAL_EMAIL = {'verify_email', 'email_change', 'password_reset', 'password_changed', 'payout_destination_changed', 'payout_destination_confirmation', 'payment_approved', 'stripe_onboarding_code', 'stripe_account_status', 'stripe_money_alert', 'stripe_payout_summary',
                   'payment_rejected', 'hold_expired', 'turn_soon_5', 'turn_ready', 'reservation_cancelled',
                   'refund_completed', 'needs_resolution', 'multiplayer_resolution', 'console_failure', 'schedule_changed', 'new_login',
                   'console_not_ready', 'staff_incident', 'owner_sale_completed', 'owner_interest', 'owner_enrolled', 'profile_adequacy_expired',
                   'owner_profile_interrupted', 'staff_profile_interrupted',
                   'profile_rejected', 'wrong_game_ended'}
OPTIONAL_EMAIL_PREF = {'queue_changed': 'email_queue_updates', 'turn_soon_15': 'email_reminders',
                       'turn_soon_10': 'email_reminders', 'turn_soon_1': 'email_reminders'}
NO_EMAIL = {'session_ending', 'session_started', 'session_ended'}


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


def _template(conn, code: str, channel: str) -> dict | None:
    if code == 'multiplayer_resolution' and channel in ('email', 'in_app'):
        body = ('A conta do segundo jogador da reserva {codigo} está indisponível. '
                'Se houver pagamento, solicite o estorno integral ou procure a equipe de suporte.')
        return {'subject': 'Reserva multiplayer indisponível', 'body_text': body, 'body_html': '<p>' + body + '</p>'}
    if code == 'refund_resolution' and channel in ('email', 'in_app'):
        body = ('O reembolso da reserva {codigo} está em análise. '
                'Entre em contato com o suporte para resolver sua reserva.')
        return {'subject': 'Reembolso da reserva em análise', 'body_text': body,
                'body_html': '<p>' + body + '</p><p><a href="{link}">Falar com o suporte</a></p>'}
    # Templates em código para disponibilizar a proteção sem migration/seed em produção.
    # Usam a mesma fila, renderização com escape e identidade dos e-mails transacionais.
    payout_templates = {
        'stripe_onboarding_code': (
            'Código para o cadastro de recebimento',
            'Olá, {nome_usuario}! Seu código para abrir o cadastro de recebimento (Stripe, teste) é {codigo}. '
            'Expira em {validade} e só pode ser usado uma vez. Não compartilhe este código. '
            'Se não foi você, ignore este e-mail e revise as sessões no seu perfil.'),
        'payout_destination_confirmation': (
            'Confirme a alteração do destino de repasse',
            'Olá, {nome_usuario}! Seu código para alterar o destino de repasse é {codigo}. '
            'Expira em {validade} e só pode ser usado uma vez. Não compartilhe este código. '
            'Se não foi você, ignore este e-mail e revise as sessões no seu perfil.'),
        'payout_destination_changed': (
            'Alerta de segurança: destino de repasse alterado',
            'Olá, {nome_usuario}! O destino de repasse foi alterado em {quando}. '
            'Tipo: {tipo}. Destino: {destino}. '
            'Se não foi você, revise as sessões no seu perfil e entre em contato com o suporte imediatamente.'),
        'owner_settlement_rejected': (
            'Atualização sobre apuração de repasse',
            'A apuração da reserva {codigo} foi encerrada sem repasse após revisão da equipe. '
            'Em caso de dúvida, fale com o suporte.'),
    }
    if code == 'wrong_game_ended' and channel in ('email', 'in_app'):
        body = ('O console não estava com {jogo}, o jogo da sua reserva {codigo}, e não conseguimos corrigir. '
                'Encerramos a sessão. {devolucao}')
        return {'subject': 'Sessão encerrada: não conseguimos abrir o seu jogo', 'body_text': 'Olá, {nome_usuario}! ' + body,
                'body_html': '<!doctype html><html lang="pt-BR"><body><p>Olá, {nome_usuario}!</p><p>' + body +
                             '</p><p><a href="{link}">Ver a reserva</a></p><p>Equipe Time de Fora</p></body></html>'}
    if code == 'stripe_onboarding_reminder' and channel in ('email', 'in_app'):
        body = ('Falta concluir o seu cadastro no Stripe (ambiente de teste). Entre no site e toque em '
                '"Completar cadastro". O repasse atual por Pix não muda.')
        return {'subject': 'Conclua seu cadastro para receber repasses', 'body_text': 'Olá, {nome_usuario}! ' + body,
                'body_html': '<!doctype html><html lang="pt-BR"><body><p>Olá, {nome_usuario}!</p><p>' + body +
                             '</p><p><a href="{link}">Completar cadastro</a></p><p>Equipe Time de Fora</p></body></html>'}
    if code == 'stripe_account_status' and channel in ('email', 'in_app'):
        body = ('{aviso} (Stripe, ambiente de teste.) O repasse atual por Pix não muda. '
                'Se não foi você, fale com o suporte imediatamente.')
        return {'subject': 'Aviso sobre o seu cadastro de recebimento', 'body_text': 'Olá, {nome_usuario}! ' + body,
                'body_html': '<!doctype html><html lang="pt-BR"><body><p>Olá, {nome_usuario}!</p><p>' + body +
                             '</p><p><a href="{link}">Ver o cadastro</a></p><p>Equipe Time de Fora</p></body></html>'}
    if code == 'stripe_money_alert' and channel in ('email', 'in_app'):
        body = 'Venda {codigo} (Stripe, ambiente de teste): {aviso}'
        return {'subject': 'Atenção: transferência no Stripe', 'body_text': body,
                'body_html': '<!doctype html><html lang="pt-BR"><body><p>' + body +
                             '</p><p><a href="{link}">Ver repasses</a></p></body></html>'}
    if code == 'stripe_payout_summary' and channel in ('email', 'in_app'):
        body = ('Repasse de {data} (Stripe, ambiente de teste): {enviado} em {vendas} venda(s). Retido até o cadastro '
                'ficar ativo: {retido}. O repasse por Pix não muda.')
        return {'subject': 'Seu repasse semanal', 'body_text': 'Olá, {nome_usuario}! ' + body,
                'body_html': '<!doctype html><html lang="pt-BR"><body><p>Olá, {nome_usuario}!</p><p>' + body +
                             '</p><p><a href="{link}">Ver meu cadastro</a></p><p>Equipe Time de Fora</p></body></html>'}
    if code in payout_templates and channel in ('email', 'in_app'):
        subject, body = payout_templates[code]
        return {'subject': subject, 'body_text': body, 'body_html': (
            '<!doctype html><html lang="pt-BR"><body style="margin:0;background:#f1edf9;'
            'color:#23163c;font-family:Arial,Helvetica,sans-serif">'
            '<table role="presentation" width="100%" cellpadding="24"><tr><td align="center">'
            '<table role="presentation" width="100%" style="max-width:560px;background:#fff;'
            'border:1px solid #dfd5f1;border-radius:20px"><tr><td style="padding:26px;'
            'background:#22123d;color:#fff;border-radius:19px 19px 0 0">'
            '<p style="color:#e7c7ff;font-weight:bold">TIME DE FORA</p><h1>' + subject + '</h1>'
            '</td></tr><tr><td style="padding:24px 26px;line-height:1.6">' + body +
            '<p><a href="{site}/perfil" style="color:#6525ad">Revisar minha conta</a></p>'
            '</td></tr><tr><td style="padding:16px 26px;color:#58436e">'
            'Mensagem automática da equipe Time de Fora.</td></tr></table></td></tr></table></body></html>')}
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
                    t = _template(conn, r['template_code'], 'email')
                    if not t:
                        raise EmailSendError('Template ausente')
                    options = ({'idempotency_key': f"notification/{r['id']}"}
                               if settings.email_provider == 'resend' else {})
                    pid = send_email(r['to_address'], render(t['subject'], r['payload'], False),
                                     render(t['body_text'], r['payload'], False),
                                     render(t['body_html'] or '', r['payload'], True), **options)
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
