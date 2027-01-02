"""Pagamentos: criação idempotente no backend, máquina de estados, webhooks, conciliação e reembolsos.
A sessão NUNCA é liberada por callback do navegador; somente por status confirmado no servidor.

Ordem dos locks de linha do fluxo financeiro (BUG-261):
1. Reservas envolvidas, por ID, incluindo a raiz quando a operação trata seu crédito.
2. Pagamentos das reservas, por ID quando houver mais de um.
3. Incidente, se houver decisão administrativa, seguido dos estornos envolvidos.

Checkout, cancelamentos, remarcações e notificações seguem essa ordem a cada
transação. A reivindicação e a revalidação pré-envio confirmam antes da
chamada ao provedor, que ocorre sem transação nem locks locais. Uma reversão
posterior à revalidação é tratada na conclusão, que adquire reserva,
pagamento e estorno antes de chamar _finish_refund.
"""
import logging
import time
from datetime import timedelta
from functools import wraps

from psycopg import Error as DatabaseError
from psycopg.errors import LockNotAvailable, DeadlockDetected, SerializationFailure
from psycopg.types.json import Jsonb

from ..config import settings
from ..core import security, timeutil
from ..core.db import after_commit, audit_event, insert, tx
from ..core.errors import AppError, bad_request, conflict, forbidden, not_found
from . import forced_end, legal, maintenance, notifications, owner_settlements, preparation, scheduling, stripe_provider
from .payment_providers import get_provider
from .payment_config import PaymentConfigError, get_effective_mp_config
from .settings_store import get_settings, without_settings_snapshot

FINAL = {'approved', 'rejected', 'cancelled', 'expired', 'refunded', 'charged_back'}
log = logging.getLogger(__name__)
ENVIRONMENT_MISMATCH = 'O ambiente deste pagamento não foi confirmado.'
LOCAL_ENVS = ('development', 'dev', 'local', 'test', 'qa')


def _effective_mp_config(conn):
    try:
        return get_effective_mp_config(conn)
    except PaymentConfigError as exc:
        raise AppError(503, 'payment_config_unavailable', str(exc)) from None
ALLOWED = {
    'created': {'pending', 'approved', 'rejected', 'cancelled', 'expired'},
    'pending': {'approved', 'rejected', 'cancelled', 'expired'},
    'approved': {'refunded', 'charged_back'},
    'rejected': {'approved'},      # ex.: notificação fora de ordem
    'cancelled': {'approved'},
    'expired': {'approved'},       # pagamento tardio (tratado por confirm_reservation)
    'refunded': set(), 'charged_back': set(),
}


def live_mode_on(conn) -> bool:
    """"Pagamentos reais" ligado (só superadmin). Lido sempre do banco, sem cache."""
    with without_settings_snapshot():
        return get_settings(conn).get('payments_live') is True


def live_mode_now() -> bool:
    """Leitura própria para /health; com o banco fora, não anuncia cobrança real."""
    try:
        with tx() as conn:
            return live_mode_on(conn)
    except DatabaseError:
        return False


def active_provider(conn) -> str:
    """O interruptor "Pagamentos reais" é o único que escolhe o provedor de cobranças novas."""
    return 'mercadopago' if live_mode_on(conn) else 'simulated'


def checkout_provider(conn, user_id) -> str:
    """Quem cobraria este usuário agora: a tela informa antes do clique e o checkout usa a mesma regra."""
    provider = active_provider(conn)
    # Card 597: Stripe (só teste) vale apenas para a lista de teste e com os pagamentos reais desligados.
    if provider != 'mercadopago' and stripe_provider.selected_for(conn, user_id):
        return 'stripe'
    return provider


def _require_simulated_access(user) -> None:
    """Fora dos ambientes locais, só a administração paga de mentira: senão o público jogaria de graça."""
    if settings.is_production or (settings.env.strip().lower() not in LOCAL_ENVS and not user.has('admin')):
        raise AppError(503, 'payments_unavailable', 'Pagamentos indisponíveis no momento. Tente novamente mais tarde.')


def is_real_payment(p) -> bool:
    return p['provider'] == 'mercadopago' and p.get('provider_environment') == 'live'


def require_real_credit(conn, payment) -> None:
    """CONF-01: com pagamentos reais, crédito pago em teste não confirma reserva."""
    if payment and live_mode_on(conn) and not is_real_payment(payment):
        raise conflict('test_payment_credit', 'Este pagamento é de teste e não libera reservas com pagamentos reais ligados.')


def validate_payment_environment() -> None:
    """Inicialização: só avisa se os pagamentos reais estão ligados com configuração incompleta.

    Nunca derruba a API: o superadmin precisa dela no ar para corrigir ou desligar pela tela, e as operações
    de pagamento releem a chave e as credenciais a cada chamada."""
    try:
        with tx() as conn:
            if not live_mode_on(conn):
                return
            try:
                config = get_effective_mp_config(conn)
            except PaymentConfigError as exc:
                log.error('Pagamentos reais ligados com configuração inválida: %s Cobranças serão recusadas.', exc)
                return
            if config.environment != 'live' or not config.access_token or not config.webhook_secret:
                log.error('Pagamentos reais ligados com configuração incompleta (ambiente live, token e segredo do '
                          'webhook são obrigatórios). Corrija em Pagamentos no painel.')
    except DatabaseError as exc:   # inclui PoolTimeout; não registrar a mensagem (pode conter a conexão)
        log.warning('Banco indisponível na inicialização (%s): pagamentos reais não verificados; a API sobe degradada.',
                    type(exc).__name__)


def _retry_schedule_contention(fn):
    @wraps(fn)
    def retry(*args, **kwargs):
        deadline = time.monotonic() + 5
        while True:
            try:
                return fn(*args, **kwargs)
            except (LockNotAvailable, DeadlockDetected, SerializationFailure):
                if time.monotonic() >= deadline:
                    raise AppError(503, 'schedule_busy', 'A agenda está sendo atualizada. Tente novamente em instantes.')
                time.sleep(0.05)
    return retry


@_retry_schedule_contention
def start_checkout(user, reservation_id, method: str, connection_consent: dict | None = None,
                   direct_proof: str | None = None, client_ip: str | None = None) -> dict:
    if method not in ('pix', 'card'):
        raise bad_request('invalid_method', 'Escolha Pix ou cartão.')
    with tx() as conn:
        maintenance.lock(conn, shared=True)
        if method == 'card' and not get_settings(conn).get('card_payments_enabled', False):
            raise bad_request('card_disabled', 'No momento aceitamos apenas Pix.')
        r = conn.execute('select r.*, g.title from reservations r join games g on g.id=r.game_id where r.id=%s for update',
                         (reservation_id,)).fetchone()
        if not r or str(r['user_id']) != user.user_id:
            raise not_found('Reserva não encontrada.')
        if r['status'] != 'pending_payment' or r['hold_expires_at'] <= timeutil.now():
            raise conflict('hold_expired', 'Esta reserva provisória expirou. Faça uma nova reserva.')
        if not scheduling.physical_slot_available(conn, r['id']):
            raise conflict('slot_taken', 'O aparelho está ocupado neste horário. Escolha outro horário.')
        legal.accept_checkout_connection(conn, r, connection_consent)
        scheduling.require_direct_connection(conn, r, user.user_id, direct_proof, client_ip)
        if r['total_cents'] == 0:
            outcome = scheduling.confirm_reservation(conn, r['id'], 'free')
            return {'free': True, 'status': outcome}
        target_provider = checkout_provider(conn, user.user_id)
        is_live = target_provider == 'mercadopago'
        allow_account_money = get_settings(conn).get('mp_account_money_enabled') is True
        is_stripe = target_provider == 'stripe'
        if is_stripe:
            if method != 'pix':
                raise bad_request('card_disabled', 'No momento aceitamos apenas Pix.')
            if not stripe_provider.configured():
                raise AppError(503, 'stripe_unavailable', 'Pagamentos indisponíveis no momento. Tente novamente mais tarde.')
        if not is_live:
            if not is_stripe:
                _require_simulated_access(user)
            # Cobrança real ainda pagável: liberar por simulação permitiria cobrar o cliente depois.
            if conn.execute("""select 1 from payments where reservation_id=%s and provider='mercadopago'
                               and coalesce(provider_environment,'live')='live' and status in ('pending','rejected') limit 1""",
                            (r['id'],)).fetchone():
                raise conflict('real_checkout_open', 'Há uma cobrança real aberta para esta reserva. '
                               'Aguarde a confirmação ou faça uma nova reserva.')
        mp_config = _effective_mp_config(conn) if is_live else None
        if is_live and mp_config.environment != 'live':
            raise AppError(503, 'mp_live_disabled', 'O ambiente de pagamentos não corresponde à configuração ativa.')
        # Só reaproveita cobrança do modo atual; a do modo anterior fica para webhook/conciliação.
        existing = conn.execute("""select * from payments where reservation_id=%s and method=%s and provider=%s
                                   and status in ('created','pending') order by created_at desc limit 1""",
                                (r['id'], method, target_provider)).fetchone()
        if existing and existing['checkout_url']:
            if existing['provider'] == 'mercadopago' and existing.get('provider_environment') != mp_config.environment:
                raise conflict('mp_environment_mismatch', 'O ambiente deste checkout não foi confirmado.')
            return {'payment_id': str(existing['id']), 'checkout_url': existing['checkout_url'],
                    'provider': existing['provider'], 'simulated': existing['provider'] == 'simulated'}
        if existing:
            p = existing
            provider = get_provider(p['provider'], mp_config) if mp_config else get_provider(p['provider'])
        else:
            attempt = conn.execute('select count(*) n from payments where reservation_id=%s', (r['id'],)).fetchone()['n']
            provider = get_provider(target_provider, mp_config) if mp_config else get_provider(target_provider)
            p = insert(conn, 'payments', {
                'reservation_id': r['id'], 'user_id': user.user_id, 'provider': provider.name, 'method': method,
                'amount_cents': r['total_cents'], 'idempotency_key': f"res-{r['id']}-{method}-{attempt + 1}",
                'expires_at': r['hold_expires_at']})
        if is_live:
            provider.live_authorized = True
            provider.allow_account_money = allow_account_money
        claim = conn.execute('''update payments set checkout_attempt_until=clock_timestamp() + interval '60 seconds'
                                where id=%s and status='created'
                                  and (checkout_attempt_until is null or checkout_attempt_until <= clock_timestamp())
                                returning checkout_attempt_until''', (p['id'],)).fetchone()
        if not claim:
            raise conflict('checkout_in_progress', 'O checkout ainda está sendo preparado. Tente novamente em instantes.')
    lease = claim['checkout_attempt_until']
    try:
        res = provider.create_checkout(p, r, r['title'], method)
    except Exception:
        with tx() as conn:
            conn.execute('update payments set checkout_attempt_until=null where id=%s and checkout_attempt_until=%s',
                         (p['id'], lease))
        raise
    with tx() as conn:
        maintenance.lock(conn, shared=True)
        with without_settings_snapshot():
            still_live = get_settings(conn).get('payments_live') is True
        if (still_live != is_live or (mp_config is not None and _effective_mp_config(conn) != mp_config)
                or (is_stripe and not stripe_provider.selected_for(conn, user.user_id))):
            raise conflict('checkout_changed', 'O ambiente de pagamentos mudou durante o checkout.')
        current = conn.execute('select * from reservations where id=%s for update', (reservation_id,)).fetchone()
        if (current['status'] != 'pending_payment' or current['hold_expires_at'] <= timeutil.now()
                or not scheduling.physical_slot_available(conn, reservation_id)):
            raise conflict('checkout_changed', 'A disponibilidade mudou durante a preparação do checkout.')
        completed = conn.execute("""update payments set status='pending', provider_preference_id=%s, checkout_url=%s, provider_environment=%s,
                                    checkout_attempt_until=null where id=%s and checkout_attempt_until=%s and status='created'""",
                                 (res['preference_id'], res['checkout_url'], mp_config.environment if mp_config is not None else 'test' if is_stripe else None, p['id'], lease)).rowcount
        if not completed:
            raise conflict('checkout_changed', 'O pagamento mudou durante a preparação do checkout.')
        insert(conn, 'payment_events', {'payment_id': p['id'], 'from_status': 'created', 'to_status': 'pending', 'source': 'api',
                                        'details': Jsonb({'method': method})})
    return {'payment_id': str(p['id']), 'checkout_url': res['checkout_url'], 'provider': provider.name,
            'simulated': provider.name == 'simulated'}


def _lock_payment_reservation(conn, payment_id):
    return conn.execute(
        'select r.* from payments p join reservations r on r.id=p.reservation_id '
        'where p.id=%s for update of r', (payment_id,),
    ).fetchone()


def full_refund_pending(conn, reservation_id):
    """Reserva já travada: estornos comprometidos atingem o valor integral."""
    return bool(conn.execute('''select 1 from payments p join refunds rf on rf.payment_id=p.id
        where p.reservation_id=%s and not p.is_duplicate and p.status='approved'
          and rf.status in ('requested','processing','completed')
        group by p.id, p.amount_cents
        having sum(rf.amount_cents) >= p.amount_cents
           and bool_or(rf.status in ('requested','processing')) limit 1''', (reservation_id,)).fetchone())


def _has_retrying_refund(conn, reservation_id) -> bool:
    """Indica se ainda há estorno pendente com retentativa automática ativa."""
    return bool(conn.execute('''select 1 from payments p join refunds rf on rf.payment_id=p.id
        where p.reservation_id=%s and not p.is_duplicate and p.status='approved'
          and (rf.status='requested' or (rf.status='processing' and rf.attempt_until is not null))
        limit 1''', (reservation_id,)).fetchone())


def resolve_pending_refund_reservation(conn, r):
    """Encaminha reserva não utilizada à equipe, preservando o compromisso de estorno."""
    note = 'O reembolso está em análise. Fale com o suporte para resolver sua reserva.'
    changed = conn.execute("""update reservations set status='needs_resolution', resolution_notes=%s
        where id=%s and status in ('confirmed','active') returning id""", (note, r['id'])).fetchone()
    if not changed:
        return
    scheduling.recompute_queue(conn, r['console_id'])
    paid = conn.execute('''select p.provider from payments p join refunds rf on rf.payment_id=p.id
        where rf.reservation_id=%s order by rf.created_at desc limit 1''', (r['id'],)).fetchone()
    label = _provider_label(paid['provider'] if paid else None)
    notifications.notify(conn, str(r['user_id']), 'needs_resolution', {'codigo': r['code']},
                         dedupe=f"refund-needs-resolution:{r['id']}", link='/suporte', template='refund_resolution')
    if _has_retrying_refund(conn, r['id']):
        staff_payload = {
            'incidente': 'Reserva com reembolso em retentativa',
            'detalhe': (f"Reserva {r['code']}: o sistema continua tentando o reembolso automaticamente durante "
                        f'queda do {label}. Não estorne manualmente enquanto houver retentativa automática, '
                        'porque isso devolveria o valor duas vezes.'),
        }
    else:
        staff_payload = {
            'incidente': 'Reserva com reembolso retido para conciliação',
            'detalhe': (f"Reserva {r['code']}: estorno retido sem retentativa automática. Confira o reembolso "
                        f'no {label} e verifique todos os movimentos antes de tomar qualquer decisão. '
                        'Não envie outro reembolso enquanto houver dúvida sobre a situação.'),
        }
    preparation.notify_staff(conn, 'staff_incident', staff_payload,
                             dedupe=f"refund-resolution:{r['id']}", link='/admin/reservas')


def apply_status(conn, payment_id, new_status: str, source: str, details: dict | None = None,
                 provider_payment_id: str | None = None, amount_cents: int | None = None, method: str | None = None,
                 approved_at=None) -> str:
    maintenance.lock(conn, shared=True)
    if new_status == 'charged_back':
        # Mesma ordem da criação: usuário antes da reserva e dos consoles.
        conn.execute('select u.id from users u join payments p on p.user_id=u.id '
                     'where p.id=%s for no key update of u', (payment_id,)).fetchone()
    if not _lock_payment_reservation(conn, payment_id):
        raise not_found('Pagamento não encontrado.')
    p = conn.execute('select * from payments where id=%s for update', (payment_id,)).fetchone()
    if not p:
        raise not_found('Pagamento não encontrado.')
    if amount_cents is not None and new_status == 'approved' and amount_cents != p['amount_cents']:
        audit_event(conn, 'payment.amount_mismatch', 'payments', p['id'], details={'expected': p['amount_cents'], 'got': amount_cents})
        new_status = 'rejected'
        details = {**(details or {}), 'reason': 'valor divergente'}
    if new_status == 'approved' and p['status'] != 'approved' and live_mode_on(conn) and not is_real_payment(p):
        # CONF-01: com pagamentos reais, só a confirmação do Mercado Pago real libera reserva.
        audit_event(conn, 'payment.test_approval_blocked', 'payments', p['id'])
        insert(conn, 'payment_events', {'payment_id': p['id'], 'from_status': p['status'], 'to_status': new_status,
                                        'source': source, 'details': Jsonb({**(details or {}), 'ignored': True})})
        return p['status']
    if new_status == p['status'] or new_status not in ALLOWED.get(p['status'], set()):
        if new_status == 'approved' and p['status'] == 'approved' and provider_payment_id and p['provider_payment_id'] and provider_payment_id != p['provider_payment_id']:
            audit_event(conn, 'payment.multiple_provider_approvals', 'payments', p['id'])
            preparation.notify_staff(conn, 'staff_incident',
                {'incidente': 'Pagamento requer conciliação manual', 'detalhe': 'Há mais de uma aprovação para o mesmo pagamento.'},
                dedupe=f"payment-multiple-approvals:{p['id']}", link='/admin/financeiro')
        if provider_payment_id and not p['provider_payment_id'] and p['provider'] in ('mercadopago', 'stripe'):
            conn.execute('update payments set provider_payment_id=%s where id=%s', (provider_payment_id, p['id']))
        insert(conn, 'payment_events', {'payment_id': p['id'], 'from_status': p['status'], 'to_status': new_status,
                                        'source': source, 'details': Jsonb({**(details or {}), 'ignored': True})})
        return p['status']
    upd = {'status': new_status}
    if provider_payment_id:
        upd['provider_payment_id'] = provider_payment_id
    if method:
        upd['method'] = method
    if new_status == 'approved':
        # Horário real da aprovação no provedor (o aviso pode chegar atrasado); nunca no futuro.
        upd['approved_at'] = min(approved_at, timeutil.now()) if approved_at else timeutil.now()
    sets = ', '.join(f'{k}=%s' for k in upd)
    conn.execute(f'update payments set {sets} where id=%s', (*upd.values(), p['id']))
    insert(conn, 'payment_events', {'payment_id': p['id'], 'from_status': p['status'], 'to_status': new_status,
                                    'source': source, 'details': Jsonb(details or {})})
    r = conn.execute('select r.*, g.title, c.name console_name from reservations r join games g on g.id=r.game_id '
                     'join consoles c on c.id=r.console_id where r.id=%s', (p['reservation_id'],)).fetchone()
    uid = str(p['user_id'])
    duplicate = None
    if new_status == 'approved':
        duplicate = conn.execute(
            "select 1 from payments where reservation_id=%s and status='approved' and id<>%s limit 1",
            (r['id'], p['id']),
        ).fetchone()
    if duplicate:
        conn.execute('update payments set is_duplicate=true where id=%s', (p['id'],))
        _request_refund(conn, p['id'], p['amount_cents'], 'Pagamento duplicado para a mesma reserva.', None)
        audit_event(conn, 'payment.duplicate_approved', 'payments', p['id'])
    elif new_status == 'approved' and r.get('multiplayer_resolution_required'):
        conn.execute("update reservations set status='needs_resolution' where id=%s and status in ('pending_payment','expired','needs_resolution')", (r['id'],))
        notifications.notify(conn, uid, 'multiplayer_resolution', {'codigo': r['code']},
                             dedupe=f"multiplayer-late-payment:{p['id']}", link='/sessoes')
        audit_event(conn, 'payment.multiplayer_resolution_required', 'payments', p['id'])
    elif new_status == 'approved' and r.get('profile_resolution_required'):
        # Adequação exige decisão explícita. Não entra no estorno de pagamento tardio.
        conn.execute("update reservations set status='needs_resolution' where id=%s", (r['id'],))
        notifications.notify(conn, uid, 'profile_adequacy_expired', {'codigo': r['code']},
                             dedupe=f"profile-payment-resolution:{p['id']}", link='/sessoes')
        audit_event(conn, 'payment.profile_resolution_required', 'payments', p['id'])
    elif (new_status == 'approved' and p.get('provider') == 'stripe' and p.get('expires_at')
            and upd['approved_at'] > p['expires_at']):
        # Card 597: o QR do Stripe pode passar do prazo da reserva. Pago depois, devolve sem confirmar.
        _request_refund(conn, p['id'], p['amount_cents'], 'Pix pago após o prazo da reserva.', None)
    elif new_status == 'approved':
        outcome = scheduling.confirm_reservation(conn, r['id'], source, approved_at=upd['approved_at'])
        if outcome == 'confirmed':
            r2 = conn.execute('select starts_at, ends_at from reservations where id=%s', (r['id'],)).fetchone()
            notifications.notify(conn, uid, 'payment_approved', {
                'jogo': r['title'], 'console': r['console_name'], 'duracao': f"{r['minutes']} minutos",
                'inicio_previsto': timeutil.fmt(r2['starts_at']), 'fim_previsto': timeutil.fmt_time(r2['ends_at']),
                'valor': timeutil.money(p['amount_cents']), 'codigo': r['code'],
                'modo': 'Início estimado (fila)' if r['mode'] == 'queue' else 'Horário reservado'},
                dedupe=f"payment_approved:{p['id']}", link=f"/sessoes/{r['id']}")
        else:
            marked = conn.execute('select multiplayer_resolution_required from reservations where id=%s', (r['id'],)).fetchone()
            if marked and marked['multiplayer_resolution_required']:
                notifications.notify(conn, uid, 'multiplayer_resolution', {'codigo': r['code']},
                                     dedupe=f"multiplayer-late-payment:{p['id']}", link='/sessoes')
                audit_event(conn, 'payment.multiplayer_resolution_required', 'payments', p['id'])
            else:
                _request_refund(conn, p['id'], p['amount_cents'], 'Pagamento aprovado após expiração da reserva; horário indisponível.', None)
    elif new_status in ('rejected', 'cancelled') and r['status'] == 'pending_payment':
        notifications.notify(conn, uid, 'payment_rejected', {'jogo': r['title'], 'codigo': r['code']},
                             dedupe=f"payment_rejected:{p['id']}:{new_status}", link=f"/checkout/{r['id']}")
    elif new_status in ('refunded', 'charged_back'):
        if new_status == 'refunded' and r['status'] == 'needs_resolution' and not p['is_duplicate']:
            refunds = conn.execute("""select * from refunds where payment_id=%s
                and status in ('requested','processing','completed') order by created_at, id for update""",
                                   (p['id'],)).fetchall()
            # A confirmação do pagamento integral só identifica o conjunto de
            # estornos quando os valores comprometidos somam exatamente o total.
            if sum(refund['amount_cents'] for refund in refunds) == p['amount_cents']:
                for refund in refunds:
                    if refund['status'] != 'completed':
                        _finish_refund(conn, r, {**p, 'status': 'refunded'}, refund, refund['provider_refund_id'])
            conn.execute("update reservations set status='refunded' where id=%s and status='needs_resolution'", (r['id'],))
            r = {**r, 'status': 'refunded'}
        if not p['is_duplicate']:
            r = {**r, 'status': _close_reversed_reservation(
                conn, r, 'refunded' if new_status == 'refunded' else 'cancelled', f'Pagamento {new_status} no provedor')}
        if not p['is_duplicate']:
            _close_rescheduled_reservations(conn, p['reservation_id'], new_status)
            forced_end.sync(conn, p['reservation_id'], 'provider')   # Card 475: partida conectada encerra em 1 minuto
        owner_settlements.refresh(conn, r['id'])      # AUD-0003: o repasse não pode seguir com pagamento revertido
        audit_event(conn, f'payment.{new_status}', 'payments', p['id'])
        if new_status == 'charged_back':
            conn.execute('''update users set booking_blocked_at=%s, booking_block_reason=%s
                            where id=%s and booking_blocked_at is null''',
                         (timeutil.now(), 'Chargeback no pagamento da reserva ' + str(r['code']), p['user_id']))
            audit_event(conn, 'user.booking_blocked', 'users', p['user_id'], reason='chargeback')
    return new_status


def _request_refund(conn, payment_id, amount_cents, reason, by_user, *, incident_id=None, intent_id=None, cancellation_request_id=None,
                    claimant_id=None, obligation_id=None, obligation_due_cents=None, staff_message=False):
    # A inserção do estorno também referencia a reserva por chave estrangeira.
    _lock_payment_reservation(conn, payment_id)
    p = conn.execute('select * from payments where id=%s for update', (payment_id,)).fetchone()
    # claimant_id: reposição que pede o estorno do pagamento da reserva de origem.
    if cancellation_request_id is not None:
        if not p:
            raise conflict('not_refundable', 'Somente pagamentos aprovados podem ser reembolsados.')
        request = conn.execute("select id from cancellation_requests where id=%s and reservation_id=%s and status='approved'", (cancellation_request_id, p['reservation_id'])).fetchone()
        if not request:
            request = conn.execute("""with recursive tree as (
                    select id from reservations where rescheduled_from=%s
                    union select r.id from reservations r join tree t on r.rescheduled_from=t.id)
                select id, reservation_id from cancellation_requests
                where id=%s and status='approved' and reservation_id in (select id from tree)""",
                (p['reservation_id'], cancellation_request_id)).fetchone()
            claimant_id = request['reservation_id'] if request else None
        if not request or p['is_duplicate']:
            raise conflict('invalid_cancellation_refund', 'Pedido de cancelamento incompatível com o pagamento.')
    if intent_id is not None:
        intended = conn.execute('''select rf.*, coalesce(rf.incident_id, ob.incident_id) effective_incident_id
            from refunds rf left join refund_obligations ob on ob.id=rf.obligation_id
            where rf.payment_id=%s and rf.intent_id=%s''', (payment_id, intent_id)).fetchone()
        if intended:
            if (intended['amount_cents'] != amount_cents or intended['reason'] != reason
                    or str(intended['requested_by']) != str(by_user)
                    or str(intended.get('effective_incident_id', intended['incident_id'])) != str(incident_id)
                    or str(intended.get('cancellation_request_id')) != str(cancellation_request_id)
                    or (obligation_id is not None and str(intended.get('obligation_id')) != str(obligation_id))):
                raise conflict('refund_intent_changed', 'A intenção de estorno já foi usada com outros dados.')
            return intended
    existing = conn.execute("""select * from refunds where payment_id=%s and amount_cents=%s and reason=%s
                               and requested_by is not distinct from %s::uuid
                               and coalesce(incident_id, (select ob.incident_id from refund_obligations ob where ob.id=refunds.obligation_id)) is not distinct from %s::uuid
                               and cancellation_request_id is not distinct from %s::uuid
                               and (%s::uuid is null or obligation_id=%s::uuid)
                               and (status in ('requested','processing') or (coalesce(incident_id, (select ob.incident_id from refund_obligations ob where ob.id=refunds.obligation_id)) is not null and status='completed' and %s::uuid is null))
                               order by created_at limit 1""", (payment_id, amount_cents, reason, by_user, incident_id, cancellation_request_id, obligation_id, obligation_id, obligation_id)).fetchone()
    if existing:
        if intent_id is not None:
            raise conflict('refund_in_progress', 'Já existe um estorno equivalente em processamento. Aguarde a confirmação.')
        return existing
    if not p or p['status'] != 'approved':
        raise conflict('not_refundable', 'Somente pagamentos aprovados podem ser reembolsados.')
    if incident_id is None and obligation_id is None and (conn.execute('''select 1 from refund_obligations ob
        where ob.payment_id=%s and not exists (select 1 from refund_obligation_resolutions rs where rs.obligation_id=ob.id)
          and coalesce((select sum(done.amount_cents) from refunds done where done.obligation_id=ob.id
              and (done.status in ('requested','processing') or
                   (done.status='completed' and done.provider_refund_id is not null))),0) < ob.amount_due_cents
        limit 1''', (payment_id,)).fetchone() or conn.execute('''select 1 from refunds rf
        left join refund_obligations ob on ob.id=rf.obligation_id
        left join refund_obligation_resolutions rs on rs.obligation_id=rf.obligation_id
        where rf.payment_id=%s and rf.status='failed' and rs.id is null
          and (ob.id is null or coalesce((select sum(done.amount_cents) from refunds done
              where done.obligation_id=ob.id and done.status='completed'
                and done.provider_refund_id is not null), 0) < ob.amount_due_cents)
        limit 1''', (payment_id,)).fetchone()):
        message = ('Há reembolso recusado pendente. Retente ou resolva a obrigação no Financeiro antes de continuar.'
                   if staff_message else 'O reembolso está em análise pela equipe.')
        raise conflict('refund_obligation_ambiguous', message)
    allocated = conn.execute("""with recursive replacements as (
        select id, status, resolution_notes from reservations where rescheduled_from=%s
        union all
        select r.id, r.status, r.resolution_notes from reservations r
        join replacements parent on r.rescheduled_from=parent.id
    ) select 1 from replacements r where r.id is distinct from %s::uuid and (r.status in ('confirmed','active')
        or (r.status='completed' and not exists (
            select 1 from game_sessions s where s.reservation_id=r.id and s.end_reason='failure'))) limit 1""",
                             (p['reservation_id'], claimant_id)).fetchone()
    if allocated and not p['is_duplicate']:
        raise conflict('credit_rescheduled', 'O valor está comprometido com uma reserva remarcada.')
    done = conn.execute("select coalesce(sum(amount_cents),0) s from refunds where payment_id=%s and status in ('requested','processing','completed')",
                        (payment_id,)).fetchone()['s']
    if amount_cents <= 0 or amount_cents + done > p['amount_cents']:
        raise bad_request('invalid_amount', 'Valor de reembolso inválido.')
    reservation = conn.execute('select multiplayer_resolution_required from reservations where id=%s', (p['reservation_id'],)).fetchone()
    if reservation and reservation['multiplayer_resolution_required'] and amount_cents != p['amount_cents'] - done:
        raise conflict('multiplayer_full_refund_required', 'Esta reserva exige estorno integral do valor restante.')
    from . import refund_obligations
    obligation = refund_obligations.for_new_attempt(
        conn, p, amount_cents, incident_id=incident_id, claimant_id=claimant_id,
        obligation_id=obligation_id, due_amount=obligation_due_cents, available_amount=p['amount_cents'] - done)
    # A referência histórica só pode aparecer em um estorno não falho por incidente.
    direct_incident = incident_id
    if incident_id and conn.execute("select 1 from refunds where incident_id=%s and status<>'failed'",
                                    (incident_id,)).fetchone():
        direct_incident = None
    rf = insert(conn, 'refunds', {'payment_id': p['id'], 'reservation_id': p['reservation_id'], 'amount_cents': amount_cents,
                                  'reason': reason, 'status': 'requested', 'requested_by': by_user,
                                  'incident_id': direct_incident, 'obligation_id': obligation['id'], 'legacy_uncertain': False, 'intent_id': intent_id,
                                  'cancellation_request_id': cancellation_request_id})
    owner_settlements.refresh(conn, p['reservation_id'])
    if not p['is_duplicate']:
        forced_end.sync(conn, p['reservation_id'], 'incident' if incident_id else 'panel' if by_user else 'system', by_user)
    return rf


def create_refund(conn, payment_id, amount_cents: int, reason: str, by_user, *, incident_id=None, intent_id=None, cancellation_request_id=None,
                  claimant_id=None, obligation_id=None, obligation_due_cents=None, staff_message=False) -> dict:
    refund = _request_refund(conn, payment_id, amount_cents, reason, by_user, incident_id=incident_id, intent_id=intent_id,
                             cancellation_request_id=cancellation_request_id, claimant_id=claimant_id,
                             obligation_id=obligation_id, obligation_due_cents=obligation_due_cents, staff_message=staff_message)
    if refund['status'] in ('completed', 'failed'):
        return refund
    return refund_after_commit(conn, refund)


def refund_after_commit(conn, refund):
    def dispatch():
        try:
            _dispatch_refund(refund['id'])
            with tx() as result_conn:
                result = result_conn.execute('select status, error, provider_refund_id, completed_at from refunds where id=%s',
                                             (refund['id'],)).fetchone()
            if result:
                refund.update(result)
        except Exception:
            log.error('Falha pós-commit no estorno id=%s; verificar retomada pelo worker', refund['id'])
            raise

    after_commit(conn, dispatch)
    return refund


def _finish_refund(conn, reservation, p, rf, pid, *, preserve_active=False):
    """Conclui com os locks de reserva, pagamento e estorno já adquiridos."""
    amount_cents = rf['amount_cents']
    by_user = rf['requested_by']
    reason = rf['reason']
    if pid and conn.execute("""select 1 from refund_obligation_resolutions
        where lower(provider_evidence)=lower(%s) and obligation_id is distinct from %s::uuid
        union all select 1 from refunds where payment_id=%s and provider_refund_id=%s and id<>%s
        and status='completed' limit 1""",
        (pid, rf.get('obligation_id'), p['id'], pid, rf['id'])).fetchone():
        conn.execute("""update refunds set status='processing', attempt_until=null,
            error='Confirmação financeira exige conciliação.' where id=%s""", (rf['id'],))
        audit_event(conn, 'refund.reconciliation_required', 'refunds', rf['id'], reason='Comprovante já vinculado.')
        preparation.notify_staff(conn, 'staff_incident', {'incidente': 'Confirmação financeira em análise',
            'detalhe': f"Reserva {reservation['code']}: confira a confirmação financeira."},
            dedupe=f"refund-evidence-conflict:{rf['id']}", link='/admin/financeiro')
        return {**rf, 'status': 'processing'}
    done = conn.execute("select coalesce(sum(amount_cents),0) s from refunds where payment_id=%s and status='completed'",
                        (p['id'],)).fetchone()['s']
    conn.execute("update refunds set status='completed', provider_refund_id=%s, completed_at=%s, attempt_until=null, error=null where id=%s",
                 (pid, timeutil.now(), rf['id']))
    if amount_cents + done == p['amount_cents'] and p['status'] == 'approved':
        conn.execute("update payments set status='refunded' where id=%s", (p['id'],))
        insert(conn, 'payment_events', {'payment_id': p['id'], 'from_status': 'approved', 'to_status': 'refunded',
                                        'source': 'admin' if by_user else 'worker', 'details': Jsonb({'refund_id': str(rf['id'])})})
    if (reservation['status'] == 'needs_resolution' and not p['is_duplicate']
            and amount_cents + done == p['amount_cents']):
        conn.execute("update reservations set status='refunded' where id=%s", (reservation['id'],))
    if (reservation['status'] in ('pending_payment', 'confirmed', 'active')
            and amount_cents + done == p['amount_cents'] and not p['is_duplicate']):
        current = conn.execute('select * from reservations where id=%s', (reservation['id'],)).fetchone()
        _close_reversed_reservation(conn, current, 'refunded', 'Estorno total do pagamento')
    incident = rf.get('incident_id')
    if not incident and rf.get('obligation_id'):
        linked = conn.execute('select incident_id from refund_obligations where id=%s', (rf['obligation_id'],)).fetchone()
        incident = linked['incident_id'] if linked else None
    if incident and not p['is_duplicate']:
        _close_refunded_replacement(conn, incident)
    if not p.get('is_duplicate') and not preserve_active:
        forced_end.sync(conn, reservation['id'], 'refund_completed', by_user)   # rede de segurança; não reinicia o prazo
    owner_settlements.refresh(conn, reservation['id'])
    notifications.notify(conn, str(p['user_id']), 'refund_completed', {'valor': timeutil.money(amount_cents), 'codigo': reservation['code']},
                         dedupe=f"refund_completed:{rf['id']}", link='/pagamentos')
    audit_event(conn, 'refund.completed', 'refunds', rf['id'], reason=reason)
    return {**rf, 'status': 'completed'}


def _close_reversed_reservation(conn, r, new_status: str, reason: str) -> str:
    """Pagamento devolvido por inteiro: reserva ainda não usada deixa de valer. Devolve o status resultante.
    Sessão que o jogador já conectou não é encerrada sozinha (AUD-0007)."""
    from . import console_power, sessions
    if r['status'] not in ('pending_payment', 'confirmed', 'active'):
        return r['status']
    conn.execute('select id from consoles where id=%s for update', (r['console_id'],))
    s = conn.execute("select * from game_sessions where reservation_id=%s and status in ('ready','active') for update",
                     (r['id'],)).fetchone()
    if r['status'] == 'active' and (not s or s['first_connected_at']):
        return r['status']
    if s:
        sessions.end_session(conn, s, 'admin')
    scheduling.release_reservation(conn, r, new_status, reason)
    after_commit(conn, lambda: console_power.standby_after_cancel(r['console_id'], r['id']))
    return new_status


def _close_refunded_replacement(conn, incident_id) -> None:
    """Reposição sem crédito restante depois do estorno do incidente deixa de valer."""
    from . import refund_policy
    r = conn.execute("""select r.* from reservations r join service_incidents i on i.reservation_id=r.id
        where i.id=%s and r.rescheduled_from is not null for update of r""", (incident_id,)).fetchone()
    if not r or refund_policy.balance(conn, r)[1]:
        return
    if r['status'] == 'needs_resolution':
        conn.execute("update reservations set status='refunded' where id=%s", (r['id'],))
    else:
        _close_reversed_reservation(conn, r, 'refunded', 'Crédito devolvido por incidente')


def _close_rescheduled_reservations(conn, reservation_id, payment_status: str) -> None:
    """Card 483: a reserva remarcada é paga pela de origem. Revertido o pagamento, a ainda não conectada cai junto."""
    rows = conn.execute("""with recursive tree as (
            select id from reservations where rescheduled_from=%s
            union select r.id from reservations r join tree t on r.rescheduled_from=t.id)
        select * from reservations where id in (select id from tree)
            and status in ('pending_payment','confirmed','active') order by id for update""", (reservation_id,)).fetchall()
    for r in rows:
        _close_reversed_reservation(conn, r, 'refunded' if payment_status == 'refunded' else 'cancelled',
                                    f'Pagamento {payment_status} no provedor (reserva remarcada)')


def dispatch_refunds(payment_id=None, *, limit=20):
    with tx() as conn:
        held = conn.execute('''select rf.id from refunds rf join payments p on p.id=rf.payment_id
            join reservations r on r.id=p.reservation_id
            where (%s::uuid is null or p.id=%s) and rf.status='processing' and rf.attempt_until is null
              and p.status='approved' and not p.is_duplicate and r.status in ('confirmed','active')
              and not exists (select 1 from game_sessions s where s.reservation_id=r.id
                              and s.status='active' and s.first_connected_at is not null)
              and (select coalesce(sum(x.amount_cents),0) from refunds x where x.payment_id=p.id
                   and x.status in ('requested','processing','completed')) >= p.amount_cents
            order by rf.created_at limit %s''', (payment_id, payment_id, limit)).fetchall()
        rows = conn.execute('''select id from refunds
                               where (%s::uuid is null or payment_id=%s)
                                 and (status='requested' or (status='processing' and attempt_until <= clock_timestamp()))
                               order by created_at limit %s''', (payment_id, payment_id, limit)).fetchall()
    for row in held:
        try:
            with tx() as conn:
                candidate = conn.execute('select payment_id from refunds where id=%s', (row['id'],)).fetchone()
                if not candidate:
                    continue
                reservation = _lock_payment_reservation(conn, candidate['payment_id'])
                current = conn.execute("select 1 from refunds where id=%s and status='processing' and attempt_until is null",
                                       (row['id'],)).fetchone()
                if current and reservation and full_refund_pending(conn, reservation['id']):
                    _resolve_held_reservation(conn, reservation)
        except Exception:
            log.exception('Falha ao encaminhar estorno retido id=%s', row['id'])
    return sum(_dispatch_refund(row['id']) for row in rows)


def _provider_label(provider) -> str:
    return 'Stripe' if provider == 'stripe' else 'Mercado Pago'


def _resolve_held_reservation(conn, reservation):
    from . import sessions
    conn.execute('select id from consoles where id=%s for update', (reservation['console_id'],))
    session = conn.execute("""select * from game_sessions where reservation_id=%s
        and status in ('ready','active') for update""", (reservation['id'],)).fetchone()
    if session and session['first_connected_at']:
        paid = conn.execute("""select p.provider from payments p join refunds rf on rf.payment_id=p.id
            where rf.reservation_id=%s order by rf.created_at desc limit 1""", (reservation['id'],)).fetchone()
        label = _provider_label(paid['provider'] if paid else None)
        if _has_retrying_refund(conn, reservation['id']):
            staff_payload = {
                'incidente': 'Reembolso em retentativa em sessão em andamento',
                'detalhe': (f"Reserva {reservation['code']}: o sistema continua tentando o reembolso automaticamente "
                            f'durante queda do {label}; a sessão continua. Não estorne manualmente enquanto '
                            'houver retentativa automática, porque isso devolveria o valor duas vezes.'),
            }
        else:
            staff_payload = {
                'incidente': 'Reembolso sem confirmação em sessão em andamento',
                'detalhe': (f"Reserva {reservation['code']}: estorno retido sem retentativa automática; confira no "
                            f'{label} e verifique todos os movimentos antes de decidir. A sessão continua. '
                            'Não envie outro reembolso enquanto houver dúvida sobre a situação.'),
            }
        preparation.notify_staff(conn, 'staff_incident', staff_payload,
                                 dedupe=f"refund-resolution:{reservation['id']}", link='/admin/sessoes')
    else:
        resolve_pending_refund_reservation(conn, reservation)
        if session:
            sessions.end_session(conn, session, 'admin')


def _hold_reversed_refund(conn, p, rf, *, sent=False, pid=None, own_unsent=False):
    # requested nunca foi enviado; processing pode ter sido aceito antes de
    # timeout/crash. Nesse caso não liberar o compromisso sem conciliação.
    status = 'processing' if sent or (rf['status'] == 'processing' and not own_unsent) else 'failed'
    reason = f"Pagamento {p['status']}; estorno bloqueado" + (' para conciliação.' if status == 'processing' else '.')
    conn.execute('''update refunds set status=%s, error=%s, attempt_until=null,
                    provider_refund_id=coalesce(%s, provider_refund_id) where id=%s''',
                 (status, reason, pid, rf['id']))
    if status == 'failed':
        owner_settlements.refresh(conn, p['reservation_id'])
    else:
        reservation = conn.execute('select code from reservations where id=%s', (p['reservation_id'],)).fetchone()
        preparation.notify_staff(conn, 'staff_incident', {
            'incidente': 'Estorno retido para conciliação',
            'detalhe': (f"Reserva {reservation['code']}: confira o pagamento e o estorno {rf['id']} no "
                        f"{_provider_label(p['provider'])} antes de qualquer ação.")},
            dedupe=f"refund-unconfirmed:{rf['id']}", link='/admin/financeiro')
    audit_event(conn, 'refund.payment_reversed', 'refunds', rf['id'], reason=reason,
                details={'payment_status': p['status'], 'refund_status': status,
                         'idempotency_key': f"refund-{rf['id']}"})


def _delay_other_environment_refund(conn, reservation, previous, rf):
    """Card 479: o pagamento é de outro ambiente do Mercado Pago. Só a restauração resolve, então a espera
    cresce com a idade do pedido (5 minutos a 1 hora) e a equipe é avisada na primeira vez."""
    conn.execute('''update refunds set attempt_until=clock_timestamp()
                        + least(greatest(clock_timestamp() - created_at, interval '5 minutes'), interval '1 hour')
                    where id=%s''', (rf['id'],))
    if previous['error'] == ENVIRONMENT_MISMATCH:
        return
    audit_event(conn, 'refund.reconciliation_required', 'refunds', rf['id'],
                reason='Pagamento de outro ambiente do Mercado Pago.', details={'idempotency_key': f"refund-{rf['id']}"})
    preparation.notify_staff(conn, 'staff_incident', {
        'incidente': 'Estorno parado: ambiente do Mercado Pago diferente',
        'detalhe': (f"Reserva {reservation['code']}: o estorno {rf['id']} é de um pagamento feito em outro ambiente. "
                    'O superadministrador deve restaurar as credenciais do ambiente original em Parâmetros; o sistema '
                    'tenta de novo sozinho, com intervalo de até 1 hora. Não estorne manualmente enquanto houver '
                    'retentativa automática, porque isso pode devolver o valor duas vezes.')},
        dedupe=f"refund-env-mismatch:{rf['id']}", link='/admin/financeiro')


def _dispatch_refund(refund_id):
    with tx() as conn:
        candidate = conn.execute('select payment_id from refunds where id=%s', (refund_id,)).fetchone()
        if not candidate or not _lock_payment_reservation(conn, candidate['payment_id']):
            return False
        p = conn.execute('select * from payments where id=%s for update', (candidate['payment_id'],)).fetchone()
        previous = conn.execute('select * from refunds where id=%s for update', (refund_id,)).fetchone()
        if previous['status'] not in ('requested', 'processing'):
            return False
        if previous['status'] == 'processing' and previous['attempt_until'] is None:
            return False  # Retido para conciliação, inclusive em chamada direta.
        if p['status'] != 'approved':
            _hold_reversed_refund(conn, p, previous)
            return False
        rf = conn.execute('''update refunds set status='processing', attempt_until=clock_timestamp() + interval '60 seconds'
                             where id=%s and (status='requested' or (status='processing' and attempt_until <= clock_timestamp()))
                             returning *''', (refund_id,)).fetchone()
        if not rf:
            return False

    try:
        with tx() as conn:
            maintenance.lock(conn, shared=True)
            _lock_payment_reservation(conn, p['id'])
            p = conn.execute('select * from payments where id=%s for update', (p['id'],)).fetchone()
            current = conn.execute('select * from refunds where id=%s for update', (refund_id,)).fetchone()
            if current['status'] != 'processing' or current['attempt_until'] != rf['attempt_until']:
                return False
            if p['status'] != 'approved':
                _hold_reversed_refund(conn, p, current, own_unsent=previous['status'] == 'requested')
                return False
            mp_config = _effective_mp_config(conn) if p['provider'] == 'mercadopago' else None
            if mp_config is not None and p.get('provider_environment') not in (None, mp_config.environment):
                raise AppError(409, 'mp_environment_mismatch', ENVIRONMENT_MISMATCH)
        # Nenhuma conexão/lock (inclusive advisory compartilhado) durante HTTP.
        # Reversão após esta checagem é inevitável sem atomicidade com o MP;
        # a conclusão revalida e retém o compromisso para conciliação.
        provider = get_provider(p['provider'], mp_config) if mp_config else get_provider(p['provider'])
        pid = provider.refund(p['provider_payment_id'] or str(p['id']), rf['amount_cents'], f"refund-{rf['id']}")
    except AppError as error:
        with tx() as conn:
            reservation = _lock_payment_reservation(conn, p['id'])
            updated = conn.execute(
                '''update refunds set status=%s, error=%s where id=%s and attempt_until=%s returning id''',
                ('failed' if error.code == 'mp_refund_error' else 'processing',
                 error.message, rf['id'], rf['attempt_until']),
            ).fetchone()
            if error.code == 'mp_refund_error' and updated:
                owner_settlements.refresh(conn, p['reservation_id'], refund_refused=True)
                if reservation and reservation['status'] == 'needs_resolution':
                    conn.execute("""update reservations set resolution_notes=%s
                        where id=%s and status='needs_resolution'""",
                        ('O reembolso foi recusado pelo provedor. Fale com o suporte para remarcar ou solicitar reembolso.',
                         reservation['id']))
                    preparation.notify_staff(conn, 'staff_incident', {
                        'incidente': 'Reembolso recusado pelo provedor',
                        'detalhe': f"Reserva {reservation['code']}: confira a recusa e ajude o cliente a remarcar ou solicitar reembolso."},
                        dedupe=f"refund-rejected:{rf['id']}", link='/admin/reservas')
            if error.code == 'mp_environment_mismatch' and updated:
                _delay_other_environment_refund(conn, reservation, current, rf)
            if error.code in ('mp_refund_unknown', 'mp_unreachable'):
                # Falha de comunicação continua tentando com a mesma chave;
                # resposta ambígua exige conciliação antes de outro envio.
                held = conn.execute('''update refunds set attempt_until=case when %s then null
                                      else clock_timestamp() + interval '5 minutes' end, error=%s
                    where id=%s and status='processing' and attempt_until=%s
                      and created_at <= clock_timestamp() - interval '15 minutes'
                    returning id''',
                    (error.code == 'mp_refund_unknown',
                     'Resultado não confirmado após 15 minutos; equipe deve conferir o estorno.',
                     rf['id'], rf['attempt_until'])).fetchone()
                if held:
                    audit_event(conn, 'refund.reconciliation_required', 'refunds', rf['id'],
                                reason='Resposta do provedor não confirmada; idade máxima excedida.',
                                details={'max_age_minutes': 15, 'idempotency_key': f"refund-{rf['id']}"})
                    if error.code == 'mp_refund_unknown':
                        preparation.notify_staff(conn, 'staff_incident', {
                            'incidente': 'Estorno retido sem confirmação do provedor',
                            'detalhe': (f"Reserva {reservation['code']}: o estorno {rf['id']} foi retido sem "
                                        f"retentativa automática. Confira no {_provider_label(p['provider'])} e verifique todos "
                                        'os movimentos antes de decidir. Não envie outro reembolso enquanto houver dúvida sobre a situação.')},
                            dedupe=f"refund-unconfirmed:{rf['id']}", link='/admin/financeiro')
                    else:
                        preparation.notify_staff(conn, 'staff_incident', {
                            'incidente': f"Estorno em retentativa ({_provider_label(p['provider'])} indisponível)",
                            'detalhe': (f"Reserva {reservation['code']}: o sistema continua tentando o estorno "
                                        f"{rf['id']} automaticamente durante queda do {_provider_label(p['provider'])}. Não estorne "
                                        'manualmente enquanto houver retentativa automática, porque isso devolveria '
                                        'o valor duas vezes.')},
                            dedupe=f"refund-retrying:{rf['id']}", link='/admin/financeiro')
                    if reservation and full_refund_pending(conn, reservation['id']):
                        _resolve_held_reservation(conn, reservation)
        return False

    try:
        return _complete_dispatched_refund(p['id'], rf, pid)
    except AppError as error:
        if error.code != 'schedule_busy':
            raise
        # O provedor já confirmou o estorno. Preserva a reivindicação para
        # retomada idempotente pelo worker, sem devolver erro 5xx ao admin.
        with tx() as conn:
            conn.execute('''update refunds set error=%s
                             where id=%s and status='processing' and attempt_until=%s''',
                         ('Repasse em conciliação; conclusão do estorno será retomada automaticamente.',
                          rf['id'], rf['attempt_until']))
        return False


@_retry_schedule_contention
def _complete_dispatched_refund(payment_id, rf, pid):
    """Repete só a conclusão em transação nova; não repete a chamada ao provedor."""
    with tx() as conn:
        maintenance.lock(conn, shared=True)
        reservation = _lock_payment_reservation(conn, payment_id)
        if not reservation:
            return False
        p = conn.execute('select * from payments where id=%s for update', (payment_id,)).fetchone()
        if not p:
            return False
        current = conn.execute("select * from refunds where id=%s and status='processing' for update",
                               (rf['id'],)).fetchone()
        if not current or current['attempt_until'] != rf['attempt_until']:
            return False
        if p['status'] != 'approved':
            _hold_reversed_refund(conn, p, current, sent=True, pid=pid)
            return False
        finished = _finish_refund(conn, reservation, p, current, pid)
    return finished['status'] == 'completed'


def record_webhook(conn, provider: str, dedupe_key: str, payload: dict, signature_valid: bool, topic: str | None,
                   resource_id: str | None, ts: int | None) -> dict | None:
    """Retorna o evento se for novo; None se duplicado (idempotência)."""
    row = conn.execute(
        """insert into webhook_events(provider, dedupe_key, topic, resource_id, signature_valid, request_ts, payload,
                                      processing_status)
           values (%s,%s,%s,%s,%s,%s,%s,%s) on conflict (provider, dedupe_key) do update
           set processing_status='received', error=null
           where webhook_events.processing_status='failed' and excluded.signature_valid returning *""",
        (provider, dedupe_key, topic, resource_id, signature_valid, ts, Jsonb(payload),
         'received' if signature_valid else 'rejected')).fetchone()
    return row


@_retry_schedule_contention
def process_mp_notification(data_id: str, webhook_id=None, expected_reference=None, mp_config=None) -> str:
    """Consulta server-to-server o pagamento no Mercado Pago e aplica o status."""
    if mp_config is None:
        with tx() as conn:
            mp_config = _effective_mp_config(conn)
    provider = get_provider('mercadopago', mp_config)
    info = provider.get_payment(data_id)
    if expected_reference is not None and (info is None or str(info.external_reference) != str(expected_reference)):
        raise AppError(502, 'mp_invalid_response', 'Referência de pagamento não confere.')
    with tx() as conn:
        maintenance.lock(conn, shared=True)
        if _effective_mp_config(conn) != mp_config:
            raise conflict('mp_config_changed', 'A configuração de pagamentos mudou durante a operação.')
        if info is None or not info.external_reference:
            if webhook_id:
                conn.execute("update webhook_events set processing_status='ignored', processed_at=%s, error='pagamento não encontrado' where id=%s",
                             (timeutil.now(), webhook_id))
            return 'ignored'
        _lock_payment_reservation(conn, info.external_reference)
        local = conn.execute('select provider, provider_environment, provider_payment_id, is_duplicate from payments where id=%s for update',
                             (info.external_reference,)).fetchone()
        if not local or local['provider'] != 'mercadopago' or local['provider_environment'] not in (None, mp_config.environment):
            raise AppError(409, 'mp_environment_mismatch', 'O ambiente deste pagamento não foi confirmado.')
        if local['provider_environment'] is None:
            conn.execute('update payments set provider_environment=%s where id=%s', (mp_config.environment, info.external_reference))
        if (getattr(info, 'raw_status', None) == 'in_mediation' and not local.get('is_duplicate')
                and (not local.get('provider_payment_id') or local['provider_payment_id'] == info.provider_payment_id)):
            conn.execute('''insert into refund_external_uncertainties(payment_id, kind, detected_at, cleared_at)
                values (%s, 'mp_mediacao', %s, null) on conflict (payment_id) do update
                set kind='mp_mediacao', revision=refund_external_uncertainties.revision+1,
                    detected_at=excluded.detected_at, cleared_at=null''', (info.external_reference, timeutil.now()))
            audit_event(conn, 'payment.mp_mediation', 'payments', info.external_reference)
            preparation.notify_staff(conn, 'staff_incident', {'incidente': 'Pagamento em mediação',
                'detalhe': 'Confira o pagamento e resolva a pendência financeira.'},
                dedupe=f"mp-mediation:{info.external_reference}", link='/admin/financeiro')
        result = apply_status(conn, info.external_reference, info.status, 'webhook',
                              {'status_detail': info.status_detail}, info.provider_payment_id, info.amount_cents, info.method,
                              approved_at=info.approved_at)
        if webhook_id:
            conn.execute("update webhook_events set processing_status='processed', processed_at=%s where id=%s",
                         (timeutil.now(), webhook_id))
        if result == 'approved':
            reservation_id = conn.execute('select reservation_id from payments where id=%s', (info.external_reference,)).fetchone()['reservation_id']
    dispatch_refunds(info.external_reference)
    if result == 'approved':
        preparation.refresh_due(reservation_id)
    return result


@_retry_schedule_contention
def simulate_provider_notification(payment_id, outcome: str, user, schedule_preparation=None) -> str:
    """SOMENTE DESENVOLVIMENTO: simula o provedor notificando o backend. Passa pelo mesmo registro de
    webhook (idempotente) e pela mesma máquina de estados usada pelo Mercado Pago.

    `schedule_preparation` recebe a reserva para preparar o console fora da requisição (Card 485);
    sem ele o preparo roda aqui mesmo (seed). Se não rodar, o worker tenta no ciclo seguinte."""
    if settings.is_production:
        raise forbidden('Pagamento simulado desabilitado neste ambiente.')
    if outcome not in ('approved', 'rejected'):
        raise bad_request('invalid_outcome', 'Resultado inválido.')
    with tx() as conn:
        maintenance.lock(conn, shared=True)   # serializa com a ativação dos pagamentos reais
        if live_mode_on(conn):
            raise forbidden('Pagamento simulado desabilitado com pagamentos reais ligados.')
        _require_simulated_access(user)
        p = conn.execute('select * from payments where id=%s', (payment_id,)).fetchone()
        if not p or p['provider'] != 'simulated' or (str(p['user_id']) != user.user_id and not user.has('admin')):
            raise not_found('Pagamento não encontrado.')
        provider_payment_id = f"sim-{security.new_token(6)}"
        ev = record_webhook(conn, 'simulated', f'{payment_id}:{outcome}', {'payment_id': str(payment_id), 'outcome': outcome},
                            True, 'payment', provider_payment_id, None)
        if ev is None:
            return conn.execute('select status from payments where id=%s', (payment_id,)).fetchone()['status']
        res = apply_status(conn, payment_id, outcome, 'webhook', {'simulated': True}, provider_payment_id,
                           p['amount_cents'], p['method'])
        conn.execute("update webhook_events set processing_status='processed', processed_at=%s where id=%s", (timeutil.now(), ev['id']))
    dispatch_refunds(payment_id)
    if res == 'approved':
        (schedule_preparation or preparation.refresh_due)(p['reservation_id'])
    return res


def reconcile_payment(payment: dict) -> str:
    with tx() as conn:
        mp_config = _effective_mp_config(conn)
    provider = get_provider('mercadopago', mp_config)
    try:
        ids = provider.search_payment_ids(str(payment['id']))
    except AppError as exc:
        if exc.code == 'mp_search_too_large':
            with tx() as conn:
                audit_event(conn, 'payment.reconciliation_review', 'payments', payment['id'])
                preparation.notify_staff(conn, 'staff_incident',
                    {'incidente': 'Pagamento requer conciliação manual', 'detalhe': 'Há muitas tentativas para o mesmo pagamento.'},
                    dedupe=f"payment-reconciliation-review:{payment['id']}", link='/admin/financeiro')
        raise
    if payment['provider_payment_id'] and payment['provider_payment_id'] not in ids:
        ids.append(payment['provider_payment_id'])
    infos = []
    for provider_id in ids:
        info = provider.get_payment(provider_id)
        if not info or str(info.external_reference) != str(payment['id']):
            raise AppError(502, 'mp_invalid_response', 'Referência de pagamento não confere.')
        infos.append(info)
    approved = [info for info in infos if info.status == 'approved']
    if len(approved) > 1:
        with tx() as conn:
            audit_event(conn, 'payment.multiple_provider_approvals', 'payments', payment['id'], details={'count': len(approved)})
            preparation.notify_staff(conn, 'staff_incident',
                {'incidente': 'Pagamento requer conciliação manual', 'detalhe': 'Há mais de uma aprovação para o mesmo pagamento.'},
                dedupe=f"payment-multiple-approvals:{payment['id']}", link='/admin/financeiro')
    # Uma aprovação tem prioridade sobre recusas anteriores. Múltiplas aprovações
    # seguem para a equipe, pois não há registro local separado para cada uma.
    candidates = approved or [info for info in infos if info.status == 'pending'] or infos
    if not candidates:
        return payment['status']
    selected = sorted(candidates, key=lambda info: info.provider_payment_id)[0]
    return process_mp_notification(selected.provider_payment_id, expected_reference=payment['id'], mp_config=mp_config)


def reconcile_pending(limit: int = 20) -> int:
    """Conciliação: consulta no provedor pagamentos pendentes (Mercado Pago) com referência conhecida."""
    limit = max(0, min(int(limit), 20))
    with tx() as conn:
        try:
            mp_config = _effective_mp_config(conn)
        except AppError as exc:
            log.warning('Conciliação de pagamentos suspensa: %s', exc.code)
            return 0
        if not mp_config.access_token:
            return 0
        now = timeutil.now()
        rows = conn.execute("""select id, provider_payment_id, status from payments
                               where provider='mercadopago' and status in ('pending', 'rejected', 'expired')
                               and created_at < %s and (last_reconciled_at is null or last_reconciled_at < %s)
                               and (status='pending' or expires_at > %s)
                               order by case when status='pending' then 0 else 1 end,
                                        last_reconciled_at nulls first, created_at, id
                               limit %s for update skip locked""",
                            (now - timedelta(minutes=2), now - timedelta(minutes=2), now - timedelta(days=2), limit)).fetchall()
        for row in rows:
            conn.execute('update payments set last_reconciled_at=%s where id=%s', (now, row['id']))
    n = 0
    for r in rows:
        try:
            reconcile_payment(r)
            n += 1
        except AppError as exc:
            log.warning('Conciliação de pagamento não concluída: %s', exc.code)
            continue
    return n
