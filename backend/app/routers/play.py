"""Rotas do jogador: reservas, cancelamento, checkout, sessões/controles, suporte. Webhooks e agentes."""
import json
import logging
import math
import copy
import re
import sys
import threading
import time
import uuid
from datetime import date as DateType, datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Header, Request, Response, UploadFile
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator
from starlette.concurrency import run_in_threadpool

from ..config import settings
from .. import turn
from ..core import security, timeutil
from ..core.permissions import money_visible
from ..core.money import scrub_money, scrub_support_money
from ..core.db import all_, audit_event, get_pool, insert, one, tx
from ..core.deps import Principal, authorize_staff, client_ip, current_user as authenticated_user, optional_user, verified_user as verified_account
from ..core.errors import AppError, bad_request, conflict, forbidden, not_found, unprocessable
from ..services import agent_incidents, agent_metrics, console_power, direct_test, legal, multiplayer, notifications, owner_settlements, payments, preparation, recovery, refund_policy, scheduling, session_feedback, sessions, settings_store, spectators, stripe_accounts, stripe_gateway, stripe_provider, stripe_statement, support, support_attachments, video_diag_store
from ..services.payment_providers import verify_mp_signature
from ..services.payment_config import PaymentConfigError, get_effective_mp_config
from ..services.settings_store import get_settings, require_enabled
from .common import SupportMessageIn, jsonable

router = APIRouter(tags=['jogador'])


def _reconnect_logger():
    logger = logging.getLogger('locaplay.reconnect')
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not any(getattr(handler, '_reconnect_handler', False) for handler in logger.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler._reconnect_handler = True
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s', datefmt='%Y-%m-%d %H:%M:%S'))
        logger.addHandler(handler)
    return logger


reconnect_log = _reconnect_logger()


def current_user(p: Principal = Depends(authenticated_user)) -> Principal:
    if 'owner' in p.roles and 'client' not in p.roles:
        raise forbidden('O papel de locatário é necessário para acessar esta ação.')
    return p


def verified_user(p: Principal = Depends(current_user)) -> Principal:
    return verified_account(p)


class ReservationIn(BaseModel):
    game_id: uuid.UUID
    minutes: int = Field(ge=10, le=scheduling.MAX_RESERVATION_MINUTES)
    mode: str = 'queue'
    start_at: datetime | None = None
    coupon_code: str | None = Field(default=None, max_length=30)
    accept_policy: bool = False
    console_id: uuid.UUID | None = None
    date: DateType | None = None
    player_count: int = Field(default=1, ge=1, le=2, strict=True)


_RESERVATION_FIELDS = (
    'id', 'code', 'status', 'mode', 'minutes', 'starts_at', 'ends_at', 'price_cents', 'discount_cents',
    'total_cents', 'hold_expires_at', 'confirmed_at', 'cancel_reason', 'resolution_notes', 'created_at',
    'client_network_test',
)


def _build_reservation_view(
    r: dict,
    game: dict | None,
    console_name: str,
    queue: dict | None,
    session: dict | None,
    payment: dict | None,
    cancellation_request: dict | None,
    server_time: str,
) -> dict:
    out = jsonable({k: r[k] for k in _RESERVATION_FIELDS})
    if r.get('player_count', 1) == 2:
        out['player_count'] = 2
    out.update({
        'game': jsonable(game),
        'console_name': console_name,
        'queue': jsonable(queue),
        'session': jsonable(session),
        'payment': jsonable(payment),
        'cancellation_request': jsonable(cancellation_request),
        'server_time': server_time,
    })
    return out


def _reservation_view(conn, r: dict) -> dict:
    g = one(conn, 'select title, slug, cover_url from games where id=%s', (r['game_id'],))
    c = one(conn, 'select name from consoles where id=%s', (r['console_id'],))
    q = one(conn, 'select position, status from queue_entries where reservation_id=%s', (r['id'],))
    s = one(conn, 'select id, status from game_sessions where reservation_id=%s', (r['id'],))
    pay = one(conn, "select id, status, method, checkout_url, provider from payments where reservation_id=%s order by created_at desc limit 1", (r['id'],))
    cr = one(conn, """select cr.status, cr.decision_notes,
                             coalesce(to_jsonb(cr)->>'request_kind', 'cancellation') as request_kind
                      from cancellation_requests cr where cr.reservation_id=%s order by cr.created_at desc limit 1""", (r['id'],))
    return _build_reservation_view(r, g, c['name'], q, s, pay, cr, timeutil.now().isoformat())


@router.post('/reservations', status_code=201)
@multiplayer.translate_conflicts
def create_reservation(body: ReservationIn, request: Request, background: BackgroundTasks,
                       p: Principal = Depends(verified_user)):
    security.rate_limit(f'reserve:{p.user_id}', 20, 600)
    from ..services import stripe_readiness
    with tx() as read_conn:
        blocked = one(read_conn, 'select booking_blocked_at from users where id=%s', (p.user_id,))
        if blocked and blocked['booking_blocked_at']:
            raise AppError(403, 'booking_blocked', 'Novas reservas estão pausadas na sua conta. Fale com o suporte.')
        legal.require_accepted(read_conn, p.user_id)
        if not legal.adult_confirmed(read_conn, p.user_id):
            raise AppError(403, 'adult_confirmation_required', 'A contratação é exclusiva para maiores de 18 anos. Confirme sua maioridade na conta antes de reservar.')
        candidates = scheduling.eligible_consoles(read_conn, body.game_id, body.console_id)
        multiplayer_refs = {}
        if body.player_count == 2:
            from ..services.consoles import console_ref
            multiplayer.require_access(read_conn, p.user_id)
            multiplayer_refs = {str(row['id']): console_ref(read_conn, row['id']) for row in candidates}
    if multiplayer_refs:
        from ..gamebridge.registry import get_adapter
        multiplayer_refs = {key: ref for key, ref in multiplayer_refs.items()
                            if callable(getattr(get_adapter(ref.method), 'multiplayer_supported', None))
                            and get_adapter(ref.method).multiplayer_supported(ref)}
    stripe_tokens = {str(uid): stripe_readiness.prepare(uid) for uid in
                     {row['owner_user_id'] for row in candidates if row['owner_user_id']}}
    with tx() as conn:
        blocked = one(conn, 'select booking_blocked_at from users where id=%s', (p.user_id,))
        if blocked and blocked['booking_blocked_at']:   # AUD-0007: chargeback aguardando análise da equipe
            raise AppError(403, 'booking_blocked', 'Novas reservas estão pausadas na sua conta. Fale com o suporte.')
        legal.require_accepted(conn, p.user_id)   # AUD-0012 / card 655: versão vigente sem aceite
        if not legal.adult_confirmed(conn, p.user_id):
            raise AppError(403, 'adult_confirmation_required', 'A contratação é exclusiva para maiores de 18 anos. Confirme sua maioridade na conta antes de reservar.')
        r = scheduling.create_reservation(p, body.game_id, body.minutes, body.mode, body.start_at, body.coupon_code,
                                          body.accept_policy, body.console_id, client_ip(request), conn, target_date=body.date,
                                          stripe_tokens=stripe_tokens, player_count=body.player_count,
                                          multiplayer_refs=multiplayer_refs)
        out = _reservation_view(conn, r)
    return out


@router.get('/me/reservations')
def my_reservations(p: Principal = Depends(current_user), scope: str = 'all'):
    with tx() as conn:
        q = """select r.*, g.title as _game_title, g.slug as _game_slug, g.cover_url as _game_cover_url,
                      c.name as _console_name
               from reservations r
               join games g on g.id = r.game_id
               join consoles c on c.id = r.console_id
               where r.user_id=%s"""
        if scope == 'upcoming':
            q += " and r.status in ('pending_payment','confirmed','active','needs_resolution')"
        rows = all_(conn, q + ' order by r.starts_at desc limit 200', (p.user_id,))
        if not rows:
            return []
        res_ids = [r['id'] for r in rows]
        queues = {
            row['reservation_id']: {'position': row['position'], 'status': row['status']}
            for row in all_(conn, 'select reservation_id, position, status from queue_entries where reservation_id = any(%s)', (res_ids,))
        }
        sessions_map = {
            row['reservation_id']: {'id': row['id'], 'status': row['status']}
            for row in all_(conn, 'select reservation_id, id, status from game_sessions where reservation_id = any(%s)', (res_ids,))
        }
        payments_map = {
            row['reservation_id']: {
                'id': row['id'], 'status': row['status'], 'method': row['method'],
                'checkout_url': row['checkout_url'], 'provider': row['provider'],
            }
            for row in all_(
                conn,
                """select distinct on (reservation_id) reservation_id, id, status, method, checkout_url, provider
                   from payments where reservation_id = any(%s) order by reservation_id, created_at desc""",
                (res_ids,),
            )
        }
        cancellations_map = {
            row['reservation_id']: {'status': row['status'], 'decision_notes': row['decision_notes'], 'request_kind': row['request_kind']}
            for row in all_(
                conn,
                """select distinct on (cr.reservation_id) cr.reservation_id, cr.status, cr.decision_notes,
                          coalesce(to_jsonb(cr)->>'request_kind', 'cancellation') as request_kind
                   from cancellation_requests cr where cr.reservation_id = any(%s) order by cr.reservation_id, cr.created_at desc""",
                (res_ids,),
            )
        }
    server_time = timeutil.now().isoformat()
    return [
        _build_reservation_view(
            r,
            {'title': r['_game_title'], 'slug': r['_game_slug'], 'cover_url': r['_game_cover_url']},
            r['_console_name'],
            queues.get(r['id']),
            sessions_map.get(r['id']),
            payments_map.get(r['id']),
            cancellations_map.get(r['id']),
            server_time,
        )
        for r in rows
    ]


_MY_QUEUES_SQL = """
    select r.*, g.title as _game_title, g.slug as _game_slug, g.cover_url as _game_cover_url, c.name as _console_name,
           s.status='active' and s.contract_starts_at <= %(now)s and s.contract_ends_at > %(now)s as _playing,
           case when s.id is not null then jsonb_build_object('id', s.id, 'status', s.status) end as _session,
           (select jsonb_build_object('id', p.id, 'status', p.status, 'method', p.method,
                                      'checkout_url', p.checkout_url, 'provider', p.provider)
              from payments p where p.reservation_id=r.id order by p.created_at desc limit 1) as _payment,
           (select jsonb_build_object('status', cr.status, 'decision_notes', cr.decision_notes,
                                      'request_kind', coalesce(to_jsonb(cr)->>'request_kind', 'cancellation'))
              from cancellation_requests cr where cr.reservation_id=r.id
             order by cr.created_at desc limit 1) as _cancellation
      from reservations r
      join games g on g.id=r.game_id
      join consoles c on c.id=r.console_id
      left join game_sessions s on s.reservation_id=r.id
     where r.user_id=%(user)s and r.status in ('confirmed','active') and r.ends_at > %(now)s
     order by r.starts_at, r.id"""


def _is_current(cached: list[dict], mine: list[dict]) -> bool:
    """A fila guardada ainda descreve as reservas do próprio jogador (lidas agora do banco)?"""
    rows = {x['id']: x for x in cached}
    return all((x := rows.get(r['id'])) is not None and x['starts_at'] == r['starts_at']
               and x['ends_at'] == r['ends_at'] and bool(x['playing']) == bool(r['_playing']) for r in mine)


@router.get('/me/queues')
def my_queues(p: Principal = Depends(current_user)):
    n = timeutil.now()
    # Card 539: tela consultada por muita gente. Uma consulta só, sem transação (nada é gravado), e a conexão é
    # devolvida antes de ler a fila do console, que é igual para todos e fica guardada por poucos segundos.
    with get_pool().connection() as conn:
        rows = all_(conn, _MY_QUEUES_SQL, {'user': p.user_id, 'now': n})
    snapshots = {}
    for console_id in {r['console_id'] for r in rows}:
        queue = scheduling.cached_queue_rows(console_id)
        if not _is_current(queue, [r for r in rows if r['console_id'] == console_id]):
            queue = scheduling.fresh_queue_rows(console_id)
        snapshots[console_id] = scheduling.public_entries(queue, p.user_id)
    server_time = timeutil.now().isoformat()
    out = []
    for r in rows:
        snapshot = snapshots[r['console_id']]
        entry = snapshot.get(r['id'])
        if not entry:
            continue
        v = _build_reservation_view(
            r, {'title': r['_game_title'], 'slug': r['_game_slug'], 'cover_url': r['_game_cover_url']},
            r['_console_name'], {'position': entry['position'], 'status': entry['status']},
            r['_session'], r['_payment'], r['_cancellation'], server_time)
        v['console_id'] = str(r['console_id'])
        v['public_queue'] = list(snapshot.values())
        out.append(v)
    return out


@router.get('/reservations/{rid}')
def get_reservation(rid: uuid.UUID, p: Principal = Depends(current_user)):
    with tx() as conn:
        r = one(conn, 'select * from reservations where id=%s', (rid,))
        if not r or (str(r['user_id']) != p.user_id and not p.is_staff):
            raise not_found('Reserva não encontrada.')
        if str(r['user_id']) != p.user_id:
            authorize_staff(p, 'operator', 'GET', '/admin/reservations', require_mfa=True)
        v = _reservation_view(conn, r)
        # card 503 (A2): na reserva de outra pessoa, os valores só vão para quem abre o Financeiro
        if str(r['user_id']) != p.user_id and not money_visible(p):
            v = scrub_money(v)  # tira também o link de checkout e valores escritos nas observações
        v['public_queue'] = scheduling.public_queue(conn, r['console_id'], p.user_id)
        cp = one(conn, '''
            select d.title, d.body, d.version, a.details from policy_documents d
            join policy_acceptances a on a.policy_id=d.id
            where a.reservation_id=%s and a.user_id=%s and d.kind='cancellation'
              and a.connection_evidence is null
              and d.version not like 'MEL-0015-%%'
            order by a.accepted_at desc limit 1
        ''', (rid, r['user_id']))
        if cp:
            snap = cp.get('details') if isinstance(cp.get('details'), dict) else {}
            if isinstance(snap.get('body'), str) and snap['body']:
                cp = {'title': snap.get('title') or cp['title'], 'body': legal.redact_cpf(snap['body']), 'version': snap.get('version') or cp['version']}
            else:
                cp = {'title': cp['title'], 'body': legal.render(conn, cp['body']), 'version': cp['version']}
        else:
            cp = one(conn, "select title, body, version from policy_documents where kind='cancellation' and is_current")
            if cp:
                cp = {**cp, 'body': legal.render(conn, cp['body'])}
        v['cancellation_policy'] = jsonable(cp)
        v['connection_policy'] = jsonable(legal.checkout_connection_policy(conn))
        if r['status'] == 'pending_payment' and str(r['user_id']) == p.user_id:
            name = payments.checkout_provider(conn, p.user_id)
            v['checkout_provider'] = {'name': name, 'environment': 'live' if name == 'mercadopago' else 'test'}
        st = get_settings(conn)
        v['refund_min_minutes'] = int(st['cancel_full_refund_min_minutes_before'])
        if str(r['user_id']) == p.user_id and r['status'] in _QUOTED_STATUSES:
            v['refund_quote'] = refund_policy.quote(conn, r, st).as_dict()
            from ..services import refund_obligations
            pay, _ = refund_policy.balance(conn, r)
            v['refund_quote']['retry_obligation_id'] = refund_obligations.retry_for_cancellation(
                conn, pay['id'] if pay else None, r['id'], v['refund_quote']['refund_cents'])
        return v


class CancelIn(BaseModel):
    reason: str = Field(default='', max_length=500)
    request_kind: Literal['cancellation', 'withdrawal'] = 'cancellation'
    expected_refund_cents: int | None = Field(default=None, ge=0)   # valor mostrado antes de confirmar
    obligation_id: uuid.UUID | None = None


_QUOTED_STATUSES = ('confirmed', 'active', 'completed', 'no_show', 'needs_resolution')


@router.post('/reservations/{rid}/cancel')
def cancel(rid: uuid.UUID, body: CancelIn, background: BackgroundTasks, p: Principal = Depends(current_user)):
    reason = (body.reason or '').strip()
    if body.request_kind == 'withdrawal':
        reason = reason or 'Exercício do direito de arrependimento (art. 49 do CDC).'
    elif len(reason) < 3:
        raise unprocessable('validation_error', 'Informe o motivo com pelo menos 3 caracteres.',
                            fields={'reason': 'Informe pelo menos 3 caracteres.'})
    ended_session_id = None
    with tx() as conn:
        r = one(conn, 'select * from reservations where id=%s', (rid,))
        if not r or str(r['user_id']) != p.user_id:
            raise not_found('Reserva não encontrada.')
        # Reposição: trava junto a origem (dona do pagamento), na ordem canônica.
        r = (recovery.lock_reservation(conn, r) if r.get('rescheduled_from')
             else one(conn, 'select * from reservations where id=%s for update', (rid,)))
        if r['status'] == 'pending_payment':
            scheduling.release_reservation(conn, r, 'cancelled', reason, p.user_id)
            background.add_task(console_power.standby_after_cancel, r['console_id'], r['id'])
            return {'status': 'cancelled', 'message': 'Reserva provisória cancelada.'}
        if r['status'] not in _QUOTED_STATUSES:
            raise conflict('not_cancellable', 'Esta reserva já foi cancelada, expirada ou reembolsada.')
        st = get_settings(conn)
        facts = refund_policy.load(conn, r)
        quote = refund_policy.evaluate(r, facts, timeutil.now(), st)
        has_req_kind = legal.has_column(conn, 'cancellation_requests', 'request_kind')
        if quote.automatic:
            # Retenção é definitiva: só vale depois de o jogador ter visto o valor.
            if (quote.retained_cents and body.expected_refund_cents is None) or (
                    body.expected_refund_cents is not None and quote.refund_cents < body.expected_refund_cents):
                raise conflict('refund_changed', 'Confira o valor da devolução antes de confirmar. ' + quote.message)
            session = one(conn, "select * from game_sessions where reservation_id=%s and status in ('ready','active')", (r['id'],))
            if session:   # console já preparado: encerra e limpa, como na decisão da equipe
                # quem cancelou foi o jogador: sem estorno de falha nem aviso de encerramento pela operação
                sessions.end_session(conn, session, 'admin', automatic_multiplayer_refund=False, notify_player=False)
                ended_session_id = session['id']
            scheduling.release_reservation(conn, r, 'cancelled', reason, p.user_id)
            decision = {'status': 'approved', 'decided_at': timeutil.now(), 'refund_cents': quote.refund_cents,
                        'decision_notes': 'Aprovado automaticamente pela política comercial. ' + quote.message}
            cancellation = one(conn, "select id from cancellation_requests where reservation_id=%s and status='requested' for update", (r['id'],))
            if cancellation:
                conn.execute('update cancellation_requests set status=%s, decided_at=%s, refund_cents=%s, decision_notes=%s where id=%s',
                             (*decision.values(), cancellation['id']))
            else:
                req_row = {'reservation_id': r['id'], 'user_id': p.user_id, 'reason': reason, **decision}
                if has_req_kind:
                    req_row['request_kind'] = body.request_kind
                cancellation = insert(conn, 'cancellation_requests', req_row)
            if quote.refund_cents:
                if body.obligation_id:
                    from ..services import refund_obligations
                    available = refund_obligations.retry_for_cancellation(conn, facts.payment['id'], r['id'], quote.refund_cents)
                    if available != str(body.obligation_id):
                        raise conflict('refund_changed', 'Confira o valor da devolução antes de confirmar.')
                payments.create_refund(conn, facts.payment['id'], quote.refund_cents,
                                       'Direito de arrependimento / cancelamento dentro da política', None,
                                       cancellation_request_id=cancellation['id'], obligation_id=body.obligation_id)
            if ended_session_id:
                owner_settlements.refresh(conn, r['id'])
                background.add_task(sessions.dispatch_agent_cleanup, ended_session_id)
            if quote.retained_cents or not quote.refund_cents:   # o aviso precisa dizer o valor e o que ficou retido
                notifications.notify(conn, p.user_id, 'cancellation_decided',
                                     {'codigo': r['code'], 'decisao': 'aprovada', 'observacao': quote.message},
                                     dedupe=f"cancel:{r['id']}", link='/pagamentos')
            else:
                notifications.notify(conn, p.user_id, 'reservation_cancelled', {'codigo': r['code']}, dedupe=f"cancel:{r['id']}", link='/pagamentos')
            background.add_task(console_power.standby_after_cancel, r['console_id'], r['id'])
            return {'status': 'cancelled', 'request_kind': body.request_kind, 'refund_cents': quote.refund_cents,
                    'retained_cents': quote.retained_cents, 'message': 'Reserva cancelada. ' + quote.message}
        if r['status'] != 'confirmed' and not facts.payment:
            raise conflict('not_cancellable', 'Esta reserva não possui cobrança elegível para cancelamento pelo site. Abra um chamado no suporte.')
        # Depois do início, sessão usada, ausência ou reserva em resolução: nunca negar automaticamente;
        # registrar pedido pelo mesmo canal da contratação para análise individual preservando o art. 49 do CDC.
        if one(conn, "select 1 from cancellation_requests where reservation_id=%s and status='requested'", (r['id'],)):
            raise conflict('already_requested', 'Já existe uma solicitação em análise.')
        req_row = {'reservation_id': r['id'], 'user_id': p.user_id, 'reason': reason}
        if has_req_kind:
            req_row['request_kind'] = body.request_kind
        insert(conn, 'cancellation_requests', req_row)
        owner_settlements.refresh(conn, r['id'])
        audit_event(conn, 'reservation.cancellation_requested', 'reservations', r['id'], reason=reason,
                    details={'request_kind': body.request_kind, 'reservation_status': r['status']})
        msg = (
            'Pedido de arrependimento registrado. A equipe analisará respeitando o art. 49 do CDC e responderá de forma fundamentada.'
            if body.request_kind == 'withdrawal'
            else 'Solicitação registrada. A equipe analisará conforme a política e a legislação aplicável, incluindo o direito de arrependimento quando cabível.'
        )
        if quote.band == 'manual' and body.request_kind != 'withdrawal':
            msg += ' Esquecer o horário ou não comparecer não dá direito a devolução.'
        return {'status': 'requested', 'request_kind': body.request_kind, 'message': msg}


class NetworkTestIn(BaseModel):
    status: Literal['good', 'poor', 'inconclusive']
    download_mbps: float | None = Field(default=None, ge=0, le=10000)
    rtt_ms: int | None = Field(default=None, ge=0, le=60000)
    jitter_ms: int | None = Field(default=None, ge=0, le=60000)
    source: Literal['checkout', 'waiting_room'] = 'waiting_room'
    reason: str | None = Field(default=None, max_length=200)

    @field_validator('download_mbps')
    @classmethod
    def _finite_download(cls, v: float | None) -> float | None:
        if v is not None and not math.isfinite(v):
            raise ValueError('Valor inválido.')
        return round(v, 1) if v is not None else None


class ConnectionConsentIn(BaseModel):
    accepted: StrictBool
    connection_test: NetworkTestIn | None = None
    version: str = Field(min_length=1, max_length=150)


class CheckoutIn(BaseModel):
    method: str
    connection_consent: ConnectionConsentIn | None = None
    direct_proof: str | None = Field(default=None, max_length=2048)


class DirectTestIn(BaseModel):
    sdp: str = Field(min_length=1, max_length=20000)


class DirectConfirmIn(BaseModel):
    probe: str = Field(min_length=1, max_length=2048)


@router.get('/reservations/{rid}/direct-test')
def direct_test_info(rid: uuid.UUID, p: Principal = Depends(verified_user)):
    return direct_test.info(p, rid)


@router.post('/reservations/{rid}/direct-test')
def direct_test_start(rid: uuid.UUID, body: DirectTestIn, request: Request, p: Principal = Depends(verified_user)):
    return direct_test.start(p, rid, body.sdp, client_ip(request))


@router.post('/reservations/{rid}/direct-test/confirm')
def direct_test_confirm(rid: uuid.UUID, body: DirectConfirmIn, request: Request, p: Principal = Depends(verified_user)):
    return direct_test.confirm(p, rid, body.probe, client_ip(request))


@router.post('/reservations/{rid}/checkout')
def checkout(rid: uuid.UUID, body: CheckoutIn, request: Request, background: BackgroundTasks,
             p: Principal = Depends(verified_user)):
    security.rate_limit(f'checkout:{p.user_id}', 20, 600)
    with tx() as conn:
        legal.require_accepted(conn, p.user_id)
    result = payments.start_checkout(p, rid, body.method,
                                     body.connection_consent.model_dump(exclude_unset=True) if body.connection_consent else None,
                                     body.direct_proof, client_ip(request))
    if result.get('free'):
        background.add_task(preparation.refresh_due, rid)
    return result


class SimOutcomeIn(BaseModel):
    outcome: str


@router.get('/payments/{pid}')
def payment_status(pid: uuid.UUID, p: Principal = Depends(current_user)):
    with tx() as conn:
        pay = one(conn, '''select pm.id, pm.status, pm.method, pm.provider, pm.amount_cents, pm.reservation_id, pm.user_id, pm.expires_at,
                                  r.code, g.title from payments pm join reservations r on r.id=pm.reservation_id
                           join games g on g.id=r.game_id where pm.id=%s''', (pid,))
    if not pay or (str(pay['user_id']) != p.user_id and not p.is_staff):
        raise not_found('Pagamento não encontrado.')
    if str(pay['user_id']) != p.user_id:
        authorize_staff(p, 'admin', 'GET', '/admin/payments', require_mfa=True)
    pay.pop('user_id')
    return {**jsonable(pay), 'simulated': pay['provider'] == 'simulated'}


@router.post('/payments/simulated/{pid}/notify')
def simulated_notify(pid: uuid.UUID, body: SimOutcomeIn, background: BackgroundTasks,
                     p: Principal = Depends(current_user)):
    status = payments.simulate_provider_notification(
        pid, body.outcome, p, lambda rid: background.add_task(preparation.refresh_due, rid))
    return {'status': status, 'simulated': True}


def _record_mp_webhook(event_key, payload, valid, topic, data_id, ts):
    """Acesso ao banco em thread: tx() síncrono dentro de handler async congela o event loop."""
    with tx() as conn:
        return payments.record_webhook(conn, 'mercadopago', event_key, payload, valid, topic, data_id, ts)


def _mark_webhook_event(event_id, outcome: str, error: str | None = None) -> None:
    with tx() as conn:
        if outcome == 'failed':
            conn.execute("update webhook_events set processing_status='failed', error=%s where id=%s", (error, event_id))
        else:
            conn.execute("update webhook_events set processing_status='ignored', processed_at=%s where id=%s",
                         (timeutil.now(), event_id))


def _payment_config_snapshot():
    with tx() as conn:
        return get_effective_mp_config(conn)


@router.post('/webhooks/mercadopago')
async def mp_webhook(request: Request, x_signature: str = Header(default=''), x_request_id: str = Header(default='')):
    try:
        # Conte os bytes efetivos, inclusive sem Content-Length ou com valor falso.
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 64 * 1024:
                raise AppError(413, 'payload_too_large', 'Payload excede o limite de 64 KiB.')
            raw.extend(chunk)
        try:
            payload = json.loads(raw or b'{}')
        except (ValueError, RecursionError):
            raise bad_request('invalid_json', 'Payload inválido.')
        if not isinstance(payload, dict) or (payload.get('data') is not None and not isinstance(payload['data'], dict)):
            raise bad_request('invalid_json', 'Payload inválido.')
        data_id = request.query_params.get('data.id') or str((payload.get('data') or {}).get('id') or '')
        topic = request.query_params.get('type') or payload.get('type') or payload.get('topic')
        if not x_signature or not x_signature.strip():
            raise AppError(401, 'invalid_signature', 'Assinatura inválida.')
        try:
            mp_config = await run_in_threadpool(_payment_config_snapshot)
        except PaymentConfigError as exc:
            raise AppError(503, 'payment_config_unavailable', str(exc)) from None
        valid, ts = verify_mp_signature(x_signature, x_request_id, data_id, mp_config.webhook_secret)
        if not valid:
            raise AppError(401, 'invalid_signature', 'Assinatura inválida.')
    except AppError as exc:
        if exc.code != 'payment_config_unavailable':
            # Só entradas rejeitadas consomem a cota: o IP pode ser de um proxy
            # compartilhado (BUG-0043); notificações válidas não podem ser bloqueadas.
            await run_in_threadpool(security.rate_limit, f'mp-webhook:{client_ip(request)}', 60, 60)
        raise
    ev = await run_in_threadpool(_record_mp_webhook, f"{x_request_id or ''}:{data_id}:{payload.get('action', '')}",
                                 payload, valid, topic, data_id, ts)
    if ev is None:
        return {'status': 'duplicate'}
    if topic != 'payment' or not data_id:
        await run_in_threadpool(_mark_webhook_event, ev['id'], 'ignored')
        return {'status': 'ignored'}
    try:
        status = await run_in_threadpool(payments.process_mp_notification, data_id, ev['id'], mp_config=mp_config)
    except AppError as e:
        await run_in_threadpool(_mark_webhook_event, ev['id'], 'failed', e.message)
        raise AppError(503, 'retry_later', 'Falha temporária; o Mercado Pago reenviará a notificação.')
    return {'status': status}


@router.post('/webhooks/stripe')
async def stripe_webhook(request: Request, stripe_signature: str = Header(default='')):
    if not stripe_provider.configured():
        raise AppError(503, 'stripe_unavailable', 'Stripe não configurado.')
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 64 * 1024:
            raise AppError(413, 'payload_too_large', 'Payload excede o limite de 64 KiB.')
        raw.extend(chunk)
    valid, ts = stripe_provider.verify_signature(stripe_signature, bytes(raw), settings.stripe_webhook_secret)
    if not valid and settings.stripe_connect_webhook_secret.startswith('whsec_'):
        # Card 597: os avisos das contas conectadas chegam por outro endpoint, com outro segredo.
        valid, ts = stripe_provider.verify_signature(stripe_signature, bytes(raw), settings.stripe_connect_webhook_secret)
    if not valid:
        await run_in_threadpool(security.rate_limit, f'stripe-webhook:{client_ip(request)}', 60, 60)
        raise AppError(401, 'invalid_signature', 'Assinatura inválida.')
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):
        raise bad_request('invalid_json', 'Payload inválido.')
    if not isinstance(payload, dict) or not isinstance(payload.get('data'), dict):
        raise bad_request('invalid_json', 'Payload inválido.')
    return {'status': await run_in_threadpool(stripe_gateway.handle_event, payload, ts)}


# Card 597 (pacote 2): cadastro de quem recebe repasse no Stripe (modo teste). Só a própria pessoa.
@router.get('/me/stripe-account')
def my_stripe_account(p: Principal = Depends(authenticated_user)):
    with tx() as conn:
        return stripe_accounts.view(conn, p.user_id)


def _own_money(p: Principal) -> None:
    """Card 575: equipe só vê dinheiro e dados de recebimento (inclusive os próprios) com o Financeiro e MFA."""
    if p.is_staff:
        authorize_staff(p, 'admin', 'GET', '/admin/stripe-batches', require_mfa=True)
        if not money_visible(p):
            raise forbidden('Esta área exige acesso ao Financeiro.')


# Card 597 (pacote 7): extrato e dados do cadastro. Sempre pelo usuário da sessão, nunca por parâmetro.
@router.get('/me/stripe-statement')
def my_stripe_statement(p: Principal = Depends(authenticated_user)):
    _own_money(p)
    security.rate_limit(f'stripe-statement:{p.user_id}', 30, 600)
    with tx() as conn:
        return stripe_statement.statement(conn, p.user_id)


@router.get('/me/stripe-account/details')
def my_stripe_account_details(p: Principal = Depends(verified_account)):
    _own_money(p)
    security.rate_limit(f'stripe-details:{p.user_id}', 30, 600)
    return stripe_statement.account_details(p.user_id)


class StripeLinkIn(BaseModel):
    code: str = Field(default='', max_length=16)


@router.post('/me/stripe-account/code')
def my_stripe_account_code(p: Principal = Depends(verified_account)):
    security.rate_limit(f'stripe-code-send:{p.user_id}', 3, 900)
    stripe_accounts.send_code(p.user_id)
    return {'message': 'Enviamos um código de confirmação para seu e-mail.'}


@router.post('/me/stripe-account/link')
def my_stripe_account_link(body: StripeLinkIn, p: Principal = Depends(verified_account)):
    security.rate_limit(f'stripe-code-try:{p.user_id}', 5, 900)
    return {'url': stripe_accounts.create_link(p.user_id, body.code.strip())}


@router.post('/me/stripe-account/sync')
def my_stripe_account_sync(returned: bool = False, p: Principal = Depends(verified_account)):
    security.rate_limit(f'stripe-onboarding-sync:{p.user_id}', 12, 600)
    with tx() as conn:
        enabled = stripe_accounts.enabled_for(conn, p.user_id)
    if enabled:
        stripe_accounts.sync(p.user_id, returned=returned)
    with tx() as conn:
        return stripe_accounts.view(conn, p.user_id)


# ----------------------------------------------------------------- sessões
class JoinIn(BaseModel):
    input_device: str


@router.post('/reservations/{rid}/network-test')
def save_reservation_network_test(rid: uuid.UUID, body: NetworkTestIn, p: Principal = Depends(current_user)):
    """Registra o último teste de conexão informado pelo dono da reserva (somente referência para suporte)."""
    security.rate_limit(f'res-net:{p.user_id}', 30, 600)
    payload = {
        'status': body.status,
        'download_mbps': body.download_mbps,
        'rtt_ms': body.rtt_ms,
        'jitter_ms': body.jitter_ms,
        'source': body.source,
        'reason': body.reason.strip() if body.reason else None,
        'tested_at': timeutil.now().isoformat(),
        'client_reported': True,
    }
    with tx() as conn:
        r = one(conn, 'select id, user_id from reservations where id=%s for update', (rid,))
        if not r or str(r['user_id']) != p.user_id:
            raise not_found('Reserva não encontrada.')
        conn.execute('update reservations set client_network_test=%s where id=%s', (Jsonb(payload), rid))
    return {'ok': True, 'network_test': payload}


@router.get('/reservations/{rid}/waiting-room')
def waiting_room(rid: uuid.UUID, background: BackgroundTasks, p: Principal = Depends(current_user)):
    with tx() as conn:
        r = one(conn, 'select * from reservations where id=%s', (rid,))
        if not r or str(r['user_id']) != p.user_id:
            raise not_found('Reserva não encontrada.')
        n = timeutil.now()
        prep = one(conn, 'select status, last_message, created_at, attempt_until, attempts from console_preparations where reservation_id=%s', (r['id'],))
        session = one(conn, "select 1 from game_sessions where reservation_id=%s and status in ('ready','active')", (r['id'],))
        # BUG-0104: a preparação pode empurrar o fim da reserva entre as leituras; relê depois de saber se está pronta,
        # para nunca devolver "pronto" com o fim antigo.
        if prep and prep['status'] == 'ready':
            r = one(conn, 'select * from reservations where id=%s', (r['id'],))
        # Console pronto = preparação concluída (acordado e jogo aberto) ou sessão já liberada (reconexão).
        ready = bool(session) or bool(prep and prep['status'] == 'ready')
        from ..services import profile_guard
        from ..services.consoles import console_ref
        ref = console_ref(conn, r['console_id'])
        if ready and profile_guard.enabled(ref):
            active = one(conn, 'select * from game_sessions where reservation_id=%s', (r['id'],))
            try:
                profile_guard.preparation_proof(conn, r['id'], ref, active=bool(active and active['status'] == 'active'))
                ready = not bool(active and active.get('profile_interrupted_at'))
            except AppError:
                ready = False
        limit = preparation.deadline(conn, r) if not ready and r['status'] == 'confirmed' else None
        if limit is not None and n >= limit and preparation.expire_due(conn, r['id'], n):
            r = one(conn, 'select * from reservations where id=%s', (r['id'],))
            prep = one(conn, 'select status, last_message, created_at, attempt_until, attempts from console_preparations where reservation_id=%s', (r['id'],))
        v = _reservation_view(conn, r)
        v['public_queue'] = scheduling.public_queue(conn, r['console_id'], p.user_id, game_id=r['game_id'])
        v['seconds_to_start'] = max(0, int((r['starts_at'] - n).total_seconds()))
        v['preparation'] = {'status': 'ready' if ready else ('pending' if prep and prep['status'] == 'ready' else (prep['status'] if prep else 'waiting')),
                            'message': preparation.public_message(prep['last_message'], retry_at=prep.get('attempt_until')) if prep and not ready else '',
                            'issue': preparation.public_issue(prep['status'], prep['last_message']) if prep and not ready else None,
                            'previous_issue': preparation.public_previous_issue(prep['status'], prep['last_message']) if prep and not ready else None,
                            'occupied': False,
                            'started_at': prep['created_at'].isoformat() if prep else None,
                            'deadline_at': limit.isoformat() if limit else None}
        paused_until = preparation.cloud_pause_until(prep, n) if not ready and prep and prep['status'] == 'pending' else None
        if paused_until:
            v['preparation'].update(status='blocked', retry_at=paused_until.isoformat(),
                                    # MEL-0070: a pausa vai além do fim da reserva; o jogador não perde tempo.
                                    ends_before_release=paused_until >= r['ends_at'])
        elif not ready and r['status'] == 'confirmed' and prep and prep['status'] == 'pending' and preparation._console_busy(conn, r):
            # Consulta somente leitura: uma escrita em console_preparations revoga espectadores.
            v['preparation']['issue'] = preparation.BUSY_PUBLIC_ISSUE
            v['preparation']['occupied'] = True
        v['console_ready'] = ready
        # BUG-0104: o join soma o tempo extra ao fim; a contagem antes de entrar já mostra o fim definitivo.
        v['contract_ends_at'] = (min(r['ends_at'] + scheduling.join_bonus(get_settings(conn)), r['blocked_until'])
                                 if ready and not session else r['ends_at']).isoformat()
        if not paused_until and limit is not None and r['starts_at'] <= n < limit and (
                (prep is None and n < r['ends_at']) or (prep and prep['status'] == 'pending')):
            background.add_task(preparation.refresh_due, r['id'])
        el = recovery.eligibility(conn, r)              # falha da plataforma: oferece remarcar ou estorno
        v['recovery'] = {'minutes': el['minutes'], 'refund_cents': el['refund_cents']} if el else None
        v['can_join'] = ready and r['status'] in ('confirmed', 'active') and r['starts_at'] <= n < r['ends_at']
        v['spectator'] = {**spectators.room_state(can_join=v['can_join'],
                           eligible=r['status'] == 'confirmed' and r.get('mode') == 'queue'),
                           # Missing optional metadata must never authorize media or add DB work.
                           'broadcast_allowed': r.get('spectator_broadcast_allowed',False),
                           'platform_code': ref.platform_code,
                           'configured': ('spectator_broadcast_allowed' in r and
                                          ref.platform_code == 'PS5' and
                                          settings_store.get_settings(conn).get('spectator_mode_enabled') is True)}
        if spectators.REVIEW_APPROVED and not v['can_join'] and v['spectator']['configured']:
            from ..services.spectator_authority import eligible, watching
            try:
                # Quem já assiste segue a regra do renew: preparo inerte de outra reserva não
                # pode parar o vídeo. A regra de admissão vale só para quem não tem concessão.
                if watching(conn, p.user_id, rid):
                    v['spectator'].update(state='available', enabled=True)
                else:
                    source, _ = eligible(conn, p.user_id, rid)
                    v['spectator'].update(
                        state='available' if source['broadcast_allowed'] else 'player_opted_out',
                        enabled=bool(source['broadcast_allowed']))
            except spectators.Denied:
                pass
        v['allocation_policy'] = ('O intervalo contratado é exclusivo. Atrasos do jogador não estendem o término; '
                                  'é possível reconectar até o fim do período. Falhas da plataforma são compensadas.')
        has_approved_payment = bool(v.get('payment') and v['payment'].get('status') == 'approved')
        has_active_req = bool(v.get('cancellation_request') and v['cancellation_request'].get('status') in ('requested', 'approved'))
        st_room = settings_store.get_settings(conn) if hasattr(conn, 'execute') else settings_store.DEFAULTS
        v['refund_min_minutes'] = int(st_room.get('cancel_full_refund_min_minutes_before', 120))
        v['within_withdrawal_window'] = bool(r.get('created_at') is not None and (n - r['created_at']) <= timedelta(days=7))
        if r.get('rescheduled_from') and hasattr(conn, 'execute'):
            has_approved_payment = bool(recovery._paid(conn, r))   # reposição: o pagamento é da origem
        v['can_request_cancellation'] = (
            not has_active_req and (
                r['status'] == 'confirmed'
                or (r['status'] in ('active', 'completed', 'no_show', 'needs_resolution') and has_approved_payment)
            )
        )
        if v['can_request_cancellation'] and hasattr(conn, 'execute'):
            facts = refund_policy.load(conn, r)
            v['refund_quote'] = refund_policy.evaluate(r, facts, n, st_room).as_dict()
            from ..services import refund_obligations
            v['refund_quote']['retry_obligation_id'] = refund_obligations.retry_for_cancellation(
                conn, facts.payment['id'] if facts.payment else None, r['id'], v['refund_quote']['refund_cents'])
            v['within_withdrawal_window'] = bool(facts.purchased_at
                                                 and n - facts.purchased_at <= refund_policy.WITHDRAWAL_WINDOW)
    if not ready and not paused_until and r['status'] == 'confirmed' and prep and prep['status'] == 'pending':
        stage = _cached_waiting_room_stage(background, ref, r['id'], prep.get('attempts'))
        if stage is not None:
            v['preparation']['stage'] = stage
            if stage == 'media_video':
                v['preparation']['previous_issue'] = None
    else:
        _forget_waiting_room_stage(r['id'])
    return v


def _waiting_room_stage(ref, reservation_id, attempts):
    """Leitura opcional fora da transação; revalida reserva e tentativa depois da rede."""
    from ..gamebridge.registry import get_adapter
    try:
        from ..services.consoles import console_ref
        expected_ref = copy.deepcopy(ref)
        adapter = get_adapter(ref.method)
        read_stage = getattr(adapter, 'preparation_stage', None)
        stage = read_stage(ref, reservation_id) if read_stage else None
        if ref != expected_ref:
            return None
        if not isinstance(stage, str) or stage not in ('device_validated', 'session_created',
                                                        'console_join', 'control_ack', 'media_video'):
            return None
        with tx() as conn:
            current = one(conn, '''select 1 from reservations r join console_preparations p on p.reservation_id=r.id
                where r.id=%s and r.console_id=%s and r.status='confirmed' and p.status='pending'
                  and p.attempts=%s
                  and not exists (select 1 from game_sessions s where s.reservation_id=r.id
                                  and s.status in ('ready','active'))''',
                (reservation_id, ref.console_id, attempts))
            same_ref = bool(current and console_ref(conn, ref.console_id) == expected_ref)
        return stage if same_ref else None
    except Exception as exc:
        # Telemetria opcional jamais modifica a resposta de negócio.
        logging.getLogger(__name__).debug('Leitura de etapa indisponível (%s).', type(exc).__name__)
        return None


# Cache restrito ao processo; a ausência também é cacheada. Nenhuma consulta de
# rede ocorre antes da resposta ou antes do refresh_due já agendado.
_stage_cache = {}
_stage_cache_lock = threading.Lock()
_STAGE_TTL = 3.0
_STAGE_MAX_AGE = 10.0
_STAGE_PENDING_TTL = 30.0
_STAGE_CACHE_MAX = 512


def _cached_waiting_room_stage(background, ref, reservation_id, attempts):
    key = (str(reservation_id), str(ref.console_id), attempts)
    now = time.monotonic()
    with _stage_cache_lock:
        previous_stage = previous_observed = None
        for other in tuple(_stage_cache):
            if other[0] != key[0] or other == key:
                continue
            if (other[1] == key[1] and type(other[2]) is int and type(attempts) is int
                    and other[2] > attempts):
                return None
            previous = _stage_cache[other]
            stamp = previous.get('observed')
            if (other[1] == key[1] and previous['ref'] == ref and stamp is not None
                    and now - stamp <= _STAGE_MAX_AGE and previous.get('stage') is not None
                    and (previous_observed is None or stamp > previous_observed)):
                previous_stage, previous_observed = previous['stage'], stamp
            del _stage_cache[other]
        entry = _stage_cache.get(key)
        same = bool(entry and entry['ref'] == ref)
        observed = entry.get('observed') if same else previous_observed if entry is None else None
        stage = (entry['stage'] if same else previous_stage) if observed is not None and now - observed <= _STAGE_MAX_AGE else None
        if same and entry['expires'] > now:
            return stage
        if len(_stage_cache) >= _STAGE_CACHE_MAX and key not in _stage_cache:
            _stage_cache.pop(next(iter(_stage_cache)))
        token = object()
        snapshot = copy.deepcopy(ref)
        _stage_cache[key] = {'ref': snapshot, 'stage': stage, 'observed': observed,
                             'expires': now + _STAGE_PENDING_TTL, 'token': token}
    background.add_task(_refresh_waiting_room_stage, key, token, copy.deepcopy(snapshot), reservation_id, attempts)
    return stage


def _current_stage_attempt(ref, reservation_id, previous_attempt):
    """Confere a identidade e a tentativa após o refresh, antes de consultar o agente."""
    from ..services.consoles import console_ref
    try:
        with tx() as conn:
            current = one(conn, '''select p.attempts from reservations r
                join console_preparations p on p.reservation_id=r.id
                where r.id=%s and r.console_id=%s and r.status='confirmed' and p.status='pending'
                  and not exists (select 1 from game_sessions s where s.reservation_id=r.id
                                  and s.status in ('ready','active'))''', (reservation_id, ref.console_id))
            if not current or console_ref(conn, ref.console_id) != ref:
                return None
            return current['attempts']
    except Exception as exc:
        logging.getLogger(__name__).debug('Tentativa de preparo indisponível (%s).', type(exc).__name__)
        return None


def _refresh_waiting_room_stage(key, token, ref, reservation_id, attempts):
    current_attempt = _current_stage_attempt(ref, reservation_id, attempts)
    with _stage_cache_lock:
        entry = _stage_cache.get(key)
        if not entry or entry['token'] is not token:
            return
        if current_attempt is None:
            del _stage_cache[key]
            return
        if current_attempt != attempts:
            new_key = (key[0], key[1], current_attempt)
            del _stage_cache[key]
            if new_key in _stage_cache:
                return
            _stage_cache[new_key] = entry
            key, attempts = new_key, current_attempt
    stage = _waiting_room_stage(ref, reservation_id, attempts)
    with _stage_cache_lock:
        entry = _stage_cache.get(key)
        if entry and entry['token'] is token:
            now = time.monotonic()
            entry.update(stage=stage, observed=now if stage is not None else None, expires=now + _STAGE_TTL)


def _forget_waiting_room_stage(reservation_id):
    with _stage_cache_lock:
        for key in tuple(_stage_cache):
            if key[0] == str(reservation_id):
                del _stage_cache[key]


class SpectatorPreferenceIn(BaseModel):
    allowed: StrictBool
    consent_version: str | None = None


@router.get('/reservations/{rid}/spectator-preference')
def spectator_preference_info(rid: uuid.UUID, response: Response, p: Principal = Depends(current_user)):
    response.headers['Cache-Control'] = 'no-store'
    with tx() as conn:
        r = one(conn, 'select * from reservations where id=%s', (rid,))
        if not r or str(r['user_id']) != p.user_id:
            raise not_found('Reserva não encontrada.')
        if settings_store.get_settings(conn).get('spectator_mode_enabled') is not True:
            raise forbidden('Modo Espectador indisponível.', code='spectator_unavailable')
        policy = spectators.consent_policy(conn)
        return {**policy, 'broadcast_allowed': bool(r.get('spectator_broadcast_allowed') and
            spectators.has_current_consent(conn, rid, p.user_id, policy['consent_version']))}


@router.put('/reservations/{rid}/spectator-preference')
def spectator_preference(rid: uuid.UUID, body: SpectatorPreferenceIn,
                         response: Response, background: BackgroundTasks, p: Principal = Depends(current_user)):
    response.headers['Cache-Control'] = 'no-store'
    with tx() as conn:
        r = one(conn, 'select * from reservations where id=%s for update', (rid,))
        if not r or str(r['user_id']) != p.user_id:
            raise not_found('Reserva não encontrada.')
        if settings_store.get_settings(conn).get('spectator_mode_enabled') is not True:
            raise forbidden('Modo Espectador indisponível.', code='spectator_unavailable')
        policy = spectators.consent_policy(conn)
        if (body.allowed and not policy['requires_screen_guard'] and
                body.consent_version != policy['consent_version']):
            raise forbidden('As informações do Modo Espectador mudaram. Recarregue e confirme novamente.',
                            code='spectator_consent_changed')
        try:
            result = spectators.set_preference(conn, r, p.user_id, body.allowed)
        except spectators.Denied:
            raise forbidden('Reserva encerrada.') from None
        audit_event(conn, 'spectator.preference', 'reservations', rid,
                    details={'allowed': body.allowed, 'consent_version': policy['consent_version'],
                             'requires_screen_guard': policy['requires_screen_guard']})
    from ..services.spectator_transport import wake_revocations
    background.add_task(wake_revocations)
    return result


class SpectatorAttemptIn(BaseModel):
    attempt_id: uuid.UUID


@router.post('/reservations/{rid}/spectator-token')
def spectator_token(rid: uuid.UUID, body: SpectatorAttemptIn, response: Response, p: Principal = Depends(current_user)):
    response.headers['Cache-Control'] = 'no-store'
    with tx() as conn:
        _own_reservation(conn, rid, p)
    _spectator_review_gate()
    from ..services import spectator_authority
    try:
        with tx() as conn:
            token, grant = spectator_authority.issue(conn, p.user_id, rid, body.attempt_id)
    except spectators.Denied:
        raise forbidden('Modo Espectador indisponível.', code='spectator_unavailable') from None
    # Admission is committed independently of every optional TURN operation.
    configuration = {'ice_servers': settings.webrtc_ice_servers}
    try:
        from ..services.spectator_transport import turn_supported
        if turn.enabled() and turn_supported(grant):
            with tx() as conn:
                current = spectator_authority.validate(conn, p.user_id, rid, token)
                if current['id'] != grant['id']:
                    raise spectators.Denied('Spectator unavailable')
                now = timeutil.now()
                ttl = turn.prepare_spectator_configuration(conn, current, now)
            # No authority lock or pool connection during provider I/O.
            servers = turn.fetch_servers(ttl=ttl) if ttl else None
            if servers:
                with tx() as conn:
                    current = spectator_authority.validate(conn, p.user_id, rid, token)
                    if current['id'] != grant['id']:
                        raise spectators.Denied('Spectator unavailable')
                if timeutil.now() < grant['expires_at']:
                    configuration = turn.build_spectator_configuration(grant, servers, ttl, now)
    except spectators.Denied:
        # An actual authority denial must still fail closed, never issue TURN.
        raise forbidden('Modo Espectador indisponível.', code='spectator_unavailable') from None
    except Exception:
        # The independent TURN transaction has rolled back, preserving admission.
        logging.getLogger(__name__).warning('TURN espectador indisponível; usando configuração ICE padrão.')
    return {'token': token, 'expires_at': grant['expires_at'].isoformat(), **configuration}



def _spectator_review_gate():
    if not spectators.REVIEW_APPROVED:
        raise forbidden('Modo Espectador indisponível: privacidade em validação.',
                        code=spectators.PRIVACY_BLOCK)


class SpectatorOfferIn(BaseModel):
    turn_ticket: str | None = Field(default=None, max_length=65536)
    type: Literal['offer']
    sdp: str = Field(min_length=1, max_length=32768)


@router.post('/reservations/{rid}/spectator-offer')
def spectator_offer(rid: uuid.UUID, body: SpectatorOfferIn, response: Response,
                    x_spectator_token: str = Header(default='', max_length=128),
                    p: Principal = Depends(current_user)):
    response.headers['Cache-Control'] = 'no-store'
    _spectator_review_gate()
    from ..services.spectator_transport import offer
    from ..gamebridge import AdapterError
    try:
        return offer(p.user_id, rid, x_spectator_token, body.model_dump())
    except (spectators.Denied, AdapterError):
        raise forbidden('Modo Espectador indisponível.', code='spectator_unavailable') from None


@router.post('/reservations/{rid}/spectator-renew')
def spectator_renew(rid: uuid.UUID, response: Response,
                    x_spectator_token: str = Header(default='', max_length=128),
                    p: Principal = Depends(current_user)):
    response.headers['Cache-Control'] = 'no-store'
    _spectator_review_gate()
    from ..services.spectator_transport import renew
    from ..gamebridge import AdapterError
    try:
        return renew(p.user_id, rid, x_spectator_token)
    except (spectators.Denied, AdapterError):
        raise forbidden('Modo Espectador indisponível.', code='spectator_unavailable') from None


@router.post('/reservations/{rid}/spectator-close')
def spectator_close(rid: uuid.UUID, body: SpectatorAttemptIn, response: Response, background: BackgroundTasks,
                    p: Principal = Depends(current_user)):
    from ..services.spectator_authority import revoke
    from ..services.spectator_transport import wake_revocations
    response.headers['Cache-Control'] = 'no-store'
    with tx() as conn:
        _own_reservation(conn, rid, p)
        revoke(conn, p.user_id, rid, body.attempt_id)
    background.add_task(wake_revocations)
    return {'ok': True}


class RescheduleIn(BaseModel):
    game_id: uuid.UUID | None = None
    console_id: uuid.UUID | None = None
    expected_starts_at: datetime | None = None


def _own_reservation(conn, rid, p) -> dict:
    r = one(conn, 'select * from reservations where id=%s', (rid,))
    if not r or str(r['user_id']) != p.user_id:
        raise not_found('Reserva não encontrada.')
    return r


@router.get('/reservations/{rid}/recovery')
def recovery_options(rid: uuid.UUID, p: Principal = Depends(verified_user)):
    """Falha da plataforma: próximo horário do mesmo jogo, outros jogos com a mesma duração e valor do estorno."""
    with tx() as conn:
        return recovery.options(conn, recovery.lock_reservation(conn, _own_reservation(conn, rid, p)))


@router.post('/reservations/{rid}/reschedule')
def reschedule(rid: uuid.UUID, body: RescheduleIn, background: BackgroundTasks, p: Principal = Depends(verified_user)):
    from ..services import stripe_readiness
    with tx() as conn:
        original = _own_reservation(conn, rid, p)
        legal.require_accepted(conn, p.user_id)
    tokens = stripe_readiness.prepare_game(original['game_id'], body.console_id)
    with tx() as conn:
        if body.expected_starts_at is not None and body.expected_starts_at.tzinfo is None:
            raise bad_request('invalid_start', 'O início esperado deve conter o fuso horário.')
        new = recovery.reschedule(conn, p, _own_reservation(conn, rid, p), body.game_id, body.console_id, body.expected_starts_at, stripe_tokens=tokens)
    background.add_task(preparation.refresh_due, new['id'])
    return {'reservation_id': str(new['id']), 'code': new['code'], 'starts_at': new['starts_at'].isoformat()}


class RecoveryRefundIn(BaseModel):
    obligation_id: uuid.UUID | None = None


@router.post('/reservations/{rid}/platform-refund')
def platform_refund(rid: uuid.UUID, body: RecoveryRefundIn | None = None, p: Principal = Depends(verified_user)):
    with tx() as conn:
        rf = recovery.refund(conn, p, _own_reservation(conn, rid, p), obligation_id=body.obligation_id if body else None)
    return {'status': rf['status'], 'amount_cents': rf['amount_cents']}


@router.post('/reservations/{rid}/join')
def join(rid: uuid.UUID, body: JoinIn, request: Request, p: Principal = Depends(verified_user)):
    return sessions.join(p, rid, body.input_device, client_ip(request), request.headers.get('user-agent', ''))


class InputIn(BaseModel):
    command: dict


class VideoReadyIn(BaseModel):
    video_generation: int = Field(ge=0, le=2**63-1, strict=True)


@router.post('/sessions/{sid}/video-ready')
def session_video_ready(sid: uuid.UUID, body: VideoReadyIn, x_input_token: str = Header(default='')):
    return sessions.video_ready(sid, x_input_token, body.video_generation)


@router.post('/sessions/{sid}/input')
def session_input(sid: uuid.UUID, body: InputIn, x_input_token: str = Header(default='')):
    """Autorização exclusivamente pelo token efêmero da sessão (verificado no servidor a cada comando)."""
    return sessions.send_input(sid, x_input_token, body.command)


@router.get('/sessions/{sid}/webrtc-config')
def session_webrtc_config(sid: uuid.UUID, response: Response, x_input_token: str = Header(default='')):
    """Servidores STUN/TURN para o navegador do jogador (exige o token de controle da sessão)."""
    now = timeutil.now()
    with tx() as conn:
        sessions._token_session(conn, sid, x_input_token, recovery=True)
        session = one(conn, 'select user_id, contract_ends_at from game_sessions where id=%s', (sid,))
        ready = turn.prepare_configuration(conn, sid, session, now)
    if not ready:
        result = {'ice_servers': settings.webrtc_ice_servers}
    else:
        # Chamada externa à Cloudflare fora da transação para não segurar conexão do pool.
        servers = turn.fetch_servers()
        if not servers:
            result = {'ice_servers': settings.webrtc_ice_servers}
        else:
            with tx() as conn:
                reserved = turn.reserve_budget(
                    conn, sid, now,
                    session['contract_ends_at'] + timedelta(seconds=settings.turn_credential_ttl_s),
                )
            result = turn.build_configuration_payload(sid, servers, now) if reserved else {'ice_servers': settings.webrtc_ice_servers}
    response.headers['Cache-Control'] = 'no-store'
    return result


class TurnUsageIn(BaseModel):
    via_relay: bool = Field(strict=True)
    bytes: int = Field(ge=0, le=10**12, strict=True)


class ReconnectEventIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    event: Literal['falha', 'peer', 'recarga']
    cause: Literal['controle_caiu', 'capacidade_esgotada', 'conexao_falhou', 'timeout_sinalizacao',
                   'timeout_primeiro_quadro', 'acesso_encerrado', 'erro_sinalizacao', 'play_here',
                   'chunk', 'page_error', 'manual_ou_desconhecida', 'inicial', 'dependencias']
    attempt: int | None = Field(default=None, ge=0, le=1000, strict=True)
    duration_ms: int | None = Field(default=None, ge=0, le=86400000, strict=True)
    changes: int | None = Field(default=None, ge=0, le=15, strict=True)


@router.post('/sessions/{sid}/reconnect-event')
def session_reconnect_event(sid: uuid.UUID, body: ReconnectEventIn, x_input_token: str = Header(default='')):
    """Registra somente códigos limitados, sem identificadores ou conteúdo do navegador."""
    with tx() as conn:
        sessions._token_session(conn, sid, x_input_token, recovery=True)
    security.rate_limit(f'reconnect-event:{sid}', 60, 60)
    reconnect_log.info(
        'event=browser.reconnect etapa=%s causa=%s tentativa=%s duracao_ms=%s alteracoes=%s',
        body.event, body.cause, body.attempt, body.duration_ms, body.changes)
    return {'ok': True}


_CODEC_RE = re.compile(r'^[A-Za-z0-9_./-]{2,32}$')
_PROFILE_RE = re.compile(r'^[0-9a-fA-F]{6}$')
_DECODER_RE = re.compile(r'^[A-Za-z0-9 _.:/+()-]{1,64}$')


class VideoDiagMetricsIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    frame_width: int | None = Field(default=None, ge=1, le=8192)
    frame_height: int | None = Field(default=None, ge=1, le=8192)
    display_width: int | None = Field(default=None, ge=1, le=16384)
    display_height: int | None = Field(default=None, ge=1, le=16384)
    device_pixel_ratio: float | None = Field(default=None, gt=0, le=16)
    physical_display_width: int | None = Field(default=None, ge=1, le=32768)
    physical_display_height: int | None = Field(default=None, ge=1, le=32768)
    scale_factor: float | None = Field(default=None, gt=0, le=32)
    frames_per_second: float | None = Field(default=None, ge=0, le=240)
    bitrate_kbps: int | None = Field(default=None, ge=0, le=200_000)
    qp_avg: float | None = Field(default=None, ge=0, le=512)
    qp_sum: int | None = Field(default=None, ge=0, le=10**12)
    frames_decoded: int | None = Field(default=None, ge=0, le=10**9)
    frames_received: int | None = Field(default=None, ge=0, le=10**9)
    frames_dropped: int | None = Field(default=None, ge=0, le=10**9)
    key_frames_decoded: int | None = Field(default=None, ge=0, le=10**9)
    pli_count: int | None = Field(default=None, ge=0, le=10**9)
    nack_count: int | None = Field(default=None, ge=0, le=10**9)
    fir_count: int | None = Field(default=None, ge=0, le=10**9)
    packets_lost: int | None = Field(default=None, ge=0, le=10**9)
    freeze_count: int | None = Field(default=None, ge=0, le=10**9)
    total_freezes_duration: float | None = Field(default=None, ge=0, le=86400)
    jitter_ms: float | None = Field(default=None, ge=0, le=60000)
    jitter_buffer_ms: float | None = Field(default=None, ge=0, le=60000)
    jitter_buffer_delay: float | None = Field(default=None, ge=0, le=10**7)
    decode_ms: float | None = Field(default=None, ge=0, le=60000)
    codec: str | None = Field(default=None, max_length=32)
    profile_level_id: str | None = Field(default=None, max_length=6)
    decoder_implementation: str | None = Field(default=None, max_length=64)
    power_efficient_decoder: StrictBool | None = None

    @field_validator('codec')
    @classmethod
    def _v_codec(cls, v):
        if v is None:
            return None
        v = v.strip()
        return v if _CODEC_RE.match(v) else None

    @field_validator('profile_level_id')
    @classmethod
    def _v_profile(cls, v):
        if v is None:
            return None
        v = v.strip().lower()
        return v if _PROFILE_RE.match(v) else None

    @field_validator('decoder_implementation')
    @classmethod
    def _v_decoder(cls, v):
        if v is None:
            return None
        v = v.strip()
        return v if _DECODER_RE.match(v) else None


class VideoDiagIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    browser_family: Literal['Chrome', 'Safari', 'Firefox', 'Edge', 'Outro'] = 'Outro'
    os_family: Literal['Windows', 'macOS', 'Linux', 'iOS', 'Android', 'Outro'] = 'Outro'
    metrics: VideoDiagMetricsIn


def _device_family_from_ua(user_agent: str, sec_ch_ua_platform: str = "") -> str | None:
    ua = (user_agent or '').lower()
    if any(device in ua for device in ('iphone', 'ipad', 'ipod')):
        return 'ios'
    if 'android' in ua:
        return 'android'
    hint = sec_ch_ua_platform.strip().lower() if isinstance(sec_ch_ua_platform, str) else ''
    if 'linux' in ua and hint == '"android"':
        return 'android'
    return 'desktop' if ua else None


@router.post('/sessions/{sid}/video-diag')
def session_video_diag(sid: uuid.UUID, body: VideoDiagIn, x_input_token: str = Header(default=''),
                       user_agent: str = Header(default=''), p: Principal | None = Depends(optional_user),
                       sec_ch_ua_platform: str = Header(default='')):
    """Telemetria amostrada de diagnóstico de vídeo (somente admin/equipe, opt-in, sem PII e sem banco)."""
    with tx() as conn:
        s = sessions._token_session(conn, sid, x_input_token, recovery=True)
        allowed = bool(p and p.is_staff)
        if not allowed:
            staff = one(conn, '''
                select 1 from role_assignments ra join roles r on r.id=ra.role_id
                where ra.user_id=%s and ra.revoked_at is null and r.code in ('operator','admin','superadmin')
                limit 1
            ''', (s['user_id'],))
            allowed = staff is not None
        if not allowed:
            raise forbidden('Telemetria de diagnóstico de vídeo disponível apenas para a equipe.')
    security.rate_limit(f'video-diag:{sid}', 12, 60)
    family = _device_family_from_ua(user_agent, sec_ch_ua_platform)
    entry = video_diag_store.record_sample(
        str(sid),
        device_family=family,
        browser_family=body.browser_family,
        os_family=body.os_family,
        metrics=body.metrics.model_dump(),
    )
    return {'ok': True, 'device_group': entry['device_group']}


@router.post('/sessions/{sid}/turn-usage')
def session_turn_usage(sid: uuid.UUID, body: TurnUsageIn, x_input_token: str = Header(default=''),
                       x_turn_report_id: str = Header(default='')):
    with tx() as conn:
        sessions._token_session(conn, sid, x_input_token, recovery=True)
        try:
            report_id = uuid.UUID(x_turn_report_id)
        except ValueError:
            raise bad_request('invalid_turn_report', 'Identificador de relatório inválido.')
        security.rate_limit(f'turn-usage:{sid}', 30, 60)
        turn.report_usage(conn, sid, report_id, body.via_relay, body.bytes)
    return {'via_relay': body.via_relay}


class WebRtcOfferIn(BaseModel):
    offer: dict


@router.post('/sessions/{sid}/webrtc')
def session_webrtc(sid: uuid.UUID, body: WebRtcOfferIn, x_input_token: str = Header(default=''),
                   user_agent: str = Header(default=''), sec_ch_ua_platform: str = Header(default='')):
    family = _device_family_from_ua(user_agent, sec_ch_ua_platform)
    video_offer = dict(body.offer)
    tablet_hint = video_offer.pop('video_android_tablet', False)
    if tablet_hint is True and 'linux' in (user_agent or '').lower() and family == 'desktop':
        family = 'android'  # Apenas seleção de vídeo; não altera autenticação ou autorização.
    return sessions.webrtc_offer(sid, x_input_token, {**video_offer, 'device_family': family})


@router.get('/sessions/{sid}')
def session_state(sid: uuid.UUID, p: Principal = Depends(current_user)):
    return sessions.session_state(p, sid)


@router.post('/sessions/{sid}/disconnect')
def session_disconnect(sid: uuid.UUID, p: Principal = Depends(current_user)):
    sessions.disconnect(p, sid)
    return {'ok': True, 'message': 'Desconectado. Você pode voltar até o fim do período contratado.'}


@router.post('/sessions/{sid}/end')
def session_end(sid: uuid.UUID, p: Principal = Depends(current_user)):
    sessions.user_end(p, sid)
    return {'ok': True}


@router.get('/me/sessions-history')
def sessions_history(p: Principal = Depends(current_user)):
    with tx() as conn:
        rows = all_(conn, '''select s.id, s.status, s.contract_starts_at, s.contract_ends_at, s.first_connected_at, s.ended_at,
                                    s.end_reason, s.seconds_used, s.input_device, g.title, r.code, r.minutes, r.id reservation_id
                             from game_sessions s join reservations r on r.id=s.reservation_id join games g on g.id=r.game_id
                             where s.user_id=%s order by s.contract_starts_at desc limit 200''', (p.user_id,))
    return jsonable(rows)


class FeedbackIn(BaseModel):
    rating: float = Field(ge=1, le=5)
    comment: str = Field(default='', max_length=1000)

    @field_validator('rating')
    @classmethod
    def _half_step(cls, v: float) -> float:
        if not math.isfinite(v) or round(v * 2) != v * 2:
            raise ValueError('A nota deve ser de 1 a 5 em passos de 0,5.')
        return round(v, 1)


@router.get('/sessions/{sid}/feedback')
def session_feedback_state(sid: uuid.UUID, p: Principal = Depends(current_user)):
    with tx() as conn:
        return jsonable(session_feedback.state(conn, p.user_id, sid))


@router.post('/sessions/{sid}/feedback', status_code=201)
def rate_session(sid: uuid.UUID, body: FeedbackIn, p: Principal = Depends(current_user)):
    security.rate_limit(f'feedback:{p.user_id}', 20, 600)
    with tx() as conn:
        return jsonable(session_feedback.create(conn, p.user_id, sid, body.rating, body.comment))


# ----------------------------------------------------------------- suporte
class TicketIn(BaseModel):
    subject: str = Field(min_length=3, max_length=140)
    category: str = 'geral'
    message: str = Field(min_length=3, max_length=5000)
    reservation_id: uuid.UUID | None = None
    read_owner_terms: bool = False
    technical_context: dict | None = None


@router.get('/support/tickets')
def my_tickets(p: Principal = Depends(current_user)):
    with tx() as conn:
        result = jsonable(all_(conn, '''select id, subject, category, status, priority, reservation_id, created_at, updated_at
                                      from support_tickets where user_id=%s and hidden_by_user_at is null
                                      order by updated_at desc, id''', (p.user_id,)))
        return scrub_support_money(result) if p.is_staff and not money_visible(p) else result


@router.delete('/support/tickets/{tid}', status_code=204)
def hide_ticket(tid: uuid.UUID, p: Principal = Depends(current_user)):
    with tx() as conn:
        t = one(conn, 'select hidden_by_user_at from support_tickets where id=%s and user_id=%s for update', (tid, p.user_id))
        if not t:
            raise not_found('Chamado não encontrado.')
        if t['hidden_by_user_at'] is None:
            conn.execute('update support_tickets set hidden_by_user_at=%s where id=%s', (timeutil.now(), tid))
            audit_event(conn, 'support.ticket_hidden_by_user', 'support_tickets', tid)


@router.post('/support/tickets', status_code=201)
def open_ticket(body: TicketIn, p: Principal = Depends(current_user)):
    if body.category not in ('geral', 'pagamento', 'sessao', 'conta', 'reembolso', 'tecnico', 'aluguel'):
        raise bad_request('invalid_category', 'Categoria inválida.')
    if body.category == 'aluguel' and not body.read_owner_terms:
        raise bad_request('owner_terms_not_read', 'Marque que você leu os termos para alugar o console.')
    with tx() as conn:
        require_enabled(conn, 'support_tickets_enabled', 'A abertura de novos chamados está desativada no momento.')
    security.rate_limit(f'ticket:{p.user_id}', 5, 3600)
    with tx() as conn:
        res_row = None
        if body.reservation_id:
            res_row = one(conn, 'select id, console_id from reservations where id=%s and user_id=%s', (body.reservation_id, p.user_id))
            if not res_row:
                raise not_found('Reserva não encontrada.')
            if not body.technical_context:
                raise unprocessable('technical_context_required', 'Dados técnicos da sessão são obrigatórios para chamados durante a partida.')
        health = None
        if res_row:
            health = one(conn, '''select status, fps, rtt_ms, checked_at from console_health_samples
                                  where console_id=%s order by checked_at desc limit 1''', (res_row['console_id'],))
        tech_ctx = support_attachments.sanitize_technical_context(body.technical_context, console_health=health) if (body.technical_context or health) else None
        t = insert(conn, 'support_tickets', {'user_id': p.user_id, 'subject': body.subject, 'category': body.category,
                                             'reservation_id': body.reservation_id,
                                             'technical_context': Jsonb(tech_ctx) if tech_ctx else None,
                                             'priority': 'high' if body.category in ('sessao', 'pagamento') else 'normal'})
        insert(conn, 'support_messages', {'ticket_id': t['id'], 'author_user_id': p.user_id, 'body': body.message})
        if body.category == 'aluguel':
            # Registra qual versao o usuario declarou ter lido. Nao e a adesao ao programa (essa e clausula por clausula).
            terms = one(conn, "select id, version from policy_documents where kind='owner_terms' and is_current")
            if terms:
                audit_event(conn, 'support.owner_terms_read', 'support_tickets', t['id'],
                            details={'policy_id': str(terms['id']), 'version': terms['version']})
    result = jsonable(t)
    return scrub_support_money(result) if p.is_staff and not money_visible(p) else result


@router.get('/support/tickets/{tid}')
def ticket(tid: uuid.UUID, p: Principal = Depends(current_user)):
    with tx() as conn:
        t = one(conn, 'select * from support_tickets where id=%s', (tid,))
        if not t or t['hidden_by_user_at'] is not None or (str(t['user_id']) != p.user_id and not p.is_staff):
            raise not_found('Chamado não encontrado.')
        if str(t['user_id']) != p.user_id:
            authorize_staff(p, 'operator', 'GET', '/admin/support/tickets/{tid}', require_mfa=True)
        msgs = support.ticket_messages(conn, tid)
        atts = support.ticket_attachments(conn, tid)
    result = {**jsonable(t), 'messages': jsonable(msgs), 'attachments': jsonable(atts)}
    return scrub_support_money(result) if p.is_staff and not money_visible(p) else result


def _validate_ticket_for_attachment(conn, tid: uuid.UUID, message_id: uuid.UUID | None, p: Principal, *, lock: bool = False) -> None:
    sql = 'select id, user_id, hidden_by_user_at, status from support_tickets where id=%s' + (' for update' if lock else '')
    t = one(conn, sql, (tid,))
    if not t or t['hidden_by_user_at'] is not None or (str(t['user_id']) != p.user_id and not p.is_staff):
        raise not_found('Chamado não encontrado.')
    if str(t['user_id']) != p.user_id:
        authorize_staff(p, 'operator', 'POST', '/admin/support/tickets/{tid}/messages', require_mfa=True)
    if t['status'] == 'closed':
        raise conflict('ticket_closed', 'Chamado encerrado. Abra um novo chamado.')
    count = one(conn, 'select count(*) n from support_attachments where ticket_id=%s and purged_at is null and not staff_only', (tid,))['n']
    if count >= support_attachments.MAX_ATTACHMENTS_PER_TICKET:
        raise bad_request('attachment_limit', f'Cada chamado aceita no máximo {support_attachments.MAX_ATTACHMENTS_PER_TICKET} imagens.')
    if message_id and not one(conn, 'select 1 from support_messages where id=%s and ticket_id=%s', (message_id, tid)):
        raise bad_request('invalid_message', 'Mensagem não encontrada neste chamado.')


@router.post('/support/tickets/{tid}/attachments', status_code=201)
def upload_ticket_attachment(
    tid: uuid.UUID,
    file: UploadFile = File(...),
    message_id: uuid.UUID | None = Form(default=None),
    p: Principal = Depends(current_user),
):
    support_attachments.require_attachments_enabled()
    security.rate_limit(f'support_attachment:{p.user_id}', 15, 600)
    raw = file.file.read(support_attachments.MAX_ATTACHMENT_BYTES + 1)
    sanitized, mime_type, ext, sha256 = support_attachments.validate_and_sanitize_image(raw)
    storage_key = f'{tid}/{uuid.uuid4()}.{ext}'
    with tx() as conn:
        _validate_ticket_for_attachment(conn, tid, message_id, p, lock=False)
    support_attachments.save_object(storage_key, sanitized, mime_type)
    try:
        with tx() as conn:
            _validate_ticket_for_attachment(conn, tid, message_id, p, lock=True)
            row = insert(conn, 'support_attachments', {
                'ticket_id': tid,
                'message_id': message_id,
                'user_id': p.user_id,
                'storage_key': storage_key,
                'mime_type': mime_type,
                'size_bytes': len(sanitized),
                'sha256': sha256,
            })
    except Exception:
        try:
            support_attachments.delete_object(storage_key)
        except Exception:  # noqa: BLE001
            pass
        raise
    return jsonable({k: row[k] for k in ('id', 'ticket_id', 'message_id', 'mime_type', 'size_bytes', 'created_at')})


@router.get('/support/attachments/{aid}')
def download_ticket_attachment(aid: uuid.UUID, p: Principal = Depends(current_user)):
    with tx() as conn:
        row = one(conn, '''select a.*, t.user_id ticket_user_id, t.hidden_by_user_at
                             from support_attachments a
                             join support_tickets t on t.id = a.ticket_id
                            where a.id=%s''', (aid,))
        from ..services.console_error_guard import evidence_visible
        if not row or row['purged_at'] is not None or not evidence_visible(row, p.is_staff):
            raise not_found('Anexo não encontrado.')
        if row.get('staff_only') or str(row['ticket_user_id']) != p.user_id:
            if not p.is_staff:
                raise not_found('Anexo não encontrado.')
            authorize_staff(p, 'operator', 'GET', '/admin/support/tickets/{tid}', require_mfa=True)
        elif row['hidden_by_user_at'] is not None:
            raise not_found('Anexo não encontrado.')
    data = support_attachments.read_object(row['storage_key'])
    ext = {'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp'}.get(row['mime_type'], 'bin')
    return Response(
        content=data,
        media_type=row['mime_type'],
        headers={
            'Cache-Control': 'no-store',
            'X-Content-Type-Options': 'nosniff',
            'Content-Disposition': f'inline; filename="anexo-{aid}.{ext}"',
        },
    )


@router.post('/support/tickets/{tid}/messages', status_code=201)
def reply(tid: uuid.UUID, body: SupportMessageIn, p: Principal = Depends(current_user)):
    with tx() as conn:
        t = one(conn, 'select * from support_tickets where id=%s for update', (tid,))
        if not t or t['hidden_by_user_at'] is not None or (str(t['user_id']) != p.user_id and not p.is_staff):
            raise not_found('Chamado não encontrado.')
        if str(t['user_id']) != p.user_id:
            authorize_staff(p, 'operator', 'POST', '/admin/support/tickets/{tid}/messages', require_mfa=True)
        result = jsonable(support.reply(conn, t, p.user_id, body.body, is_staff=p.is_staff and str(t['user_id']) != p.user_id))
        return scrub_support_money(result) if p.is_staff and not money_visible(p) else result


# ----------------------------------------------------------------- ConsoleAgent
class LeaseOperationIn(BaseModel):
    session_id: uuid.UUID | None = None
    reservation_id: uuid.UUID | None = None
    job_running: bool = False


class LeaseRenewalIn(BaseModel):
    generation: int = Field(gt=0)
    console_id: uuid.UUID
    binding: str = Field(pattern=r'^[0-9a-f]{64}$')
    operation: LeaseOperationIn


@router.post('/agents/operational-leases/renew')
def renew_operational_lease(body: LeaseRenewalIn, authorization: str = Header(default='')):
    from ..services import operational_leases
    token = authorization.removeprefix('Bearer ').strip()
    if not token:
        raise AppError(401, 'auth_required', 'Token do agente ausente.')
    with tx() as conn:
        agent = one(conn, 'select id from console_agents where credential_hash=%s', (security.sha256(token),))
    if not agent:
        raise AppError(401, 'invalid_agent', 'Agente não autorizado.')
    grant = operational_leases.renew_for_agent(agent['id'], body.model_dump(), body.operation.model_dump())
    return {'operational_lease': grant}


class MultiplayerGateSignalIn(BaseModel):
    console_id: uuid.UUID
    agent_boot_id: uuid.UUID
    lease_generation: int = Field(gt=0, strict=True)
    binding: str = Field(pattern=r'^[0-9a-f]{64}$')
    operation: Literal['begin', 'opened', 'guest_begin', 'closed', 'failed']
    gate_generation: int = Field(ge=0, strict=True)
    clean: StrictBool = False


@router.post('/agents/multiplayer-gate/signal')
def multiplayer_gate_signal(body: MultiplayerGateSignalIn, authorization: str = Header(default='')):
    from ..services import mel0049_gate
    token = authorization.removeprefix('Bearer ').strip()
    if not token:
        raise AppError(401, 'auth_required', 'Token do agente ausente.')
    with tx() as conn:
        agent = one(conn, 'select id from console_agents where credential_hash=%s', (security.sha256(token),))
    if not agent:
        raise AppError(401, 'invalid_agent', 'Agente não autorizado.')
    return mel0049_gate.agent_signal(agent['id'], body.model_dump())


FLEET_ONLINE_SECONDS = 120  # o agente envia sinal a cada ~30 s


@router.get('/agents/fleet')
def agent_fleet(authorization: str = Header(default='')):
    """Agentes e o PC de cada um, para o painel local do PC do agente (MEL-0097). Só com token de agente.
    Devolve apenas nome, PC cadastrado, versão, estado e contagens: nunca credenciais, endereços nem dados de clientes."""
    token = authorization.removeprefix('Bearer ').strip()
    if not token:
        raise AppError(401, 'auth_required', 'Token do agente ausente.')
    n = timeutil.now()
    with tx() as conn:
        me = one(conn, 'select id from console_agents where credential_hash=%s', (security.sha256(token),))
        if not me:
            raise AppError(401, 'invalid_agent', 'Agente não autorizado.')
        rows = all_(conn, """select a.id, a.name, a.host_name, a.agent_version, a.status, a.last_heartbeat_at,
                                    a.max_simultaneous_consoles,
                                    (select count(*) from console_connection_configs c where c.agent_id=a.id) as consoles,
                                    (select count(*) from console_connection_configs c
                                      where c.agent_id=a.id and c.last_check_at >= %s
                                        and coalesce((select s.status from console_health_samples s where s.console_id=c.console_id
                                                       order by s.checked_at desc limit 1), 'offline') in ('online', 'degraded')) as consoles_online
                               from console_agents a
                              where not a.is_simulated
                              order by a.created_at, a.name""", (n - timedelta(seconds=FLEET_ONLINE_SECONDS),))
    agents = []
    for r in rows:
        beat = r['last_heartbeat_at']
        if beat is None:
            state = 'unknown'
        elif r['status'] == 'online' and (n - beat).total_seconds() <= FLEET_ONLINE_SECONDS:
            state = 'online'
        else:
            state = 'offline'
        agents.append({'name': r['name'], 'host_name': r['host_name'], 'agent_version': r['agent_version'], 'status': state,
                       'last_heartbeat_at': beat.isoformat() if beat else None, 'consoles': r['consoles'],
                       'consoles_online': r['consoles_online'] if state == 'online' else 0,
                       'max_simultaneous_consoles': r['max_simultaneous_consoles'], 'self': r['id'] == me['id']})
    return {'agents': agents}


@router.get('/agents/active-players')
def agent_active_players(request: Request, authorization: str = Header(default='')):
    """Nome público (username) do jogador com sessão ativa nos consoles deste agente.
    Só com token de agente; devolve apenas {console_id: username}, sem e-mail, nome civil ou dados sensíveis."""
    security.rate_limit(f'agent-players-ip:{client_ip(request)}', 120, 60)
    token = authorization.removeprefix('Bearer ').strip()
    if not token:
        raise AppError(401, 'auth_required', 'Token do agente ausente.')
    with tx() as conn:
        me = one(conn, 'select id from console_agents where credential_hash=%s', (security.sha256(token),))
    if not me:
        raise AppError(401, 'invalid_agent', 'Agente não autorizado.')
    security.rate_limit(f'agent-players:{me["id"]}', 60, 60)
    with tx() as conn:
        rows = all_(conn, """select s.console_id, btrim(u.username) as username
                               from game_sessions s
                               join console_connection_configs c on c.console_id=s.console_id
                               join users u on u.id=s.user_id
                              where c.agent_id=%s
                                and s.status in ('ready', 'active')
                                and u.deleted_at is null
                                and nullif(btrim(u.username), '') is not null""", (me['id'],))
    return {'players': {str(r['console_id']): r['username'] for r in rows}}


class Ps5DisconnectScreenIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    session_id: uuid.UUID
    agent_sequence: int = Field(ge=0, le=(1 << 63) - 1, strict=True)
    image_base64: str = Field(min_length=1, max_length=280000, repr=False)


@router.post('/agents/ps5-disconnect-screen')
def agent_ps5_disconnect_screen(body: Ps5DisconnectScreenIn, authorization: str = Header(default='')):
    """Somente agente responsável e queda recente; imagem nunca é persistida."""
    from ..services import ps5_screen_ai
    if not authorization.startswith('Bearer ') or not authorization[7:].strip():
        raise AppError(401, 'auth_required', 'Token do agente ausente.')
    token = authorization[7:].strip()
    with tx() as conn:
        agent = one(conn, 'select id from console_agents where credential_hash=%s', (security.sha256(token),))
        if not agent:
            raise AppError(401, 'invalid_agent', 'Agente não autorizado.')
        screen_settings = get_settings(conn)
        if screen_settings.get('ps5_disconnect_ai_enabled') is not True:
            raise AppError(503, 'screen_ai_disabled', 'Classificação de tela indisponível.')
        outage = one(conn, """select o.id from session_console_outages o
            join game_sessions s on s.id=o.session_id
            join console_connection_configs c on c.console_id=s.console_id
            join consoles d on d.id=s.console_id join platforms p on p.id=d.platform_id
            where s.id=%s and c.agent_id=%s and s.status='active' and p.code='PS5'
              and o.agent_sequence=%s and o.started_at >= now() - interval '10 minutes'
              and o.started_at <= now() and o.id=(select z.id from session_console_outages z
                  where z.session_id=s.id order by z.started_at desc,z.id desc limit 1)""",
            (body.session_id, agent['id'], body.agent_sequence))
        if not outage:
            raise AppError(403, 'screen_event_invalid', 'Evento de desconexão indisponível.')
        cfg = one(conn, 'select * from ai_provider_config where id=1')
    image = ps5_screen_ai.prepare(cfg, body.image_base64)
    # Cota persistente e atômica por evento e por dia UTC.
    # Erros do provedor também consomem cota; nenhuma resposta é registrada.
    # Chave ausente ou valor inválido gravado direto no banco volta ao padrão.
    limits = {}
    for key, maximum in settings_store.PS5_SCREEN_LIMIT_MAX.items():
        value = screen_settings.get(key)
        limits[key] = value if type(value) is int and 1 <= value <= maximum else settings_store.DEFAULTS[key]
    security.rate_limit(f"ps5-screen-event:{outage['id']}", limits['ps5_screen_limit_per_outage'], 86400)
    day = timeutil.now().strftime('%Y-%m-%d')
    security.rate_limit(f'ps5-screen-day:{day}', limits['ps5_screen_limit_per_day'], 86400)
    return ps5_screen_ai.classify_prepared(cfg, image)


class HeartbeatIn(BaseModel):
    agent_version: str | None = None
    agent_boot_id: uuid.UUID | None = None
    consoles: list[dict] = []
    metrics: Any = None  # card 547: opcional e validado à parte, para nunca recusar o heartbeat


@router.post('/agents/heartbeat')
def agent_heartbeat(body: HeartbeatIn, authorization: str = Header(default='')):
    """Heartbeat/telemetria do ConsoleAgent. Autenticação por token Bearer (hash em console_agents).
    Métricas aceitas apenas como medidas reais informadas pelo agente; nada é inventado aqui."""
    token = authorization.removeprefix('Bearer ').strip()
    if not token:
        raise AppError(401, 'auth_required', 'Token do agente ausente.')
    n = timeutil.now()
    with tx(heartbeat=True) as conn:
        ag = one(conn, """update console_agents
                             set last_heartbeat_at=%s, status='online', agent_version=coalesce(%s, agent_version)
                           where credential_hash=%s
                           returning id, max_simultaneous_consoles,
                                     exists (
                                         select 1
                                         from service_incidents i
                                         join consoles c on c.id = i.console_id
                                         join console_connection_configs cfg on cfg.console_id = c.id
                                         where i.kind = 'agent_offline'
                                           and i.resolved_at is null
                                           and i.reservation_id is null
                                           and i.created_by is null
                                           and c.deleted_at is null
                                           and c.status <> 'disabled'
                                           and cfg.agent_id = console_agents.id
                                     ) as has_open_agent_offline""",
                 (n, body.agent_version, security.sha256(token)))
        if not ag:
            raise AppError(401, 'invalid_agent', 'Agente não autorizado.')
        if body.agent_boot_id is not None:
            from ..services import mel0049_gate
            mel0049_gate.agent_restarted(conn, ag['id'], body.agent_boot_id)
        if ag.get('has_open_agent_offline'):
            try:
                with conn.transaction():
                    agent_incidents.close_for_agent(conn, ag['id'], n, trigger='agent_heartbeat')
            except Exception as error:  # noqa: BLE001 - falha no incidente nunca derruba o heartbeat
                logging.getLogger(__name__).warning(
                    'Falha ao encerrar incidente agent_offline no heartbeat (%s).', type(error).__name__,
                )
        fields = ('fps', 'bitrate_kbps', 'rtt_ms', 'jitter_ms', 'packet_loss_pct', 'frames_dropped', 'input_latency_ms', 'temperature_c')
        for c in body.consoles[:32]:
            owned = one(conn, 'select console_id from console_connection_configs where console_id=%s and agent_id=%s',
                        (c.get('console_id'), ag['id']))
            if not owned:
                continue
            from ..services import profile_guard
            from ..services.console_reconnect import lock_session
            session = one(conn, "select id from game_sessions where console_id=%s and status in ('ready','active')", (owned['console_id'],))
            if session:
                locked = lock_session(conn, session['id'], skip_locked=True)
                if locked:
                    profile_guard.apply_status(conn, locked, c, n)
            vals = {k: c.get(k) for k in fields if isinstance(c.get(k), (int, float))}
            status = c.get('status') if c.get('status') in ('online', 'degraded', 'offline', 'error') else 'online'
            conn.execute(f"insert into console_health_samples(console_id, agent_id, status{''.join(', ' + k for k in vals)}) "
                         f"values (%s,%s,%s{', %s' * len(vals)})", (owned['console_id'], ag['id'], status, *vals.values()))
            conn.execute('update console_connection_configs set last_check_at=%s where console_id=%s', (n, owned['console_id']))
    values = agent_metrics.clean(body.metrics)
    if values and agent_metrics.due(ag['id'], n):
        # Transação separada: falha nas métricas (ex.: migração ainda não aplicada) não desfaz o heartbeat.
        try:
            with tx(heartbeat=True) as conn:
                agent_metrics.record(conn, ag['id'], values, n)
        except Exception as error:  # noqa: BLE001
            logging.getLogger(__name__).warning('Métricas do agente não gravadas (%s).', type(error).__name__)
    return {'ok': True, 'server_time': n.isoformat(),
            'max_simultaneous_consoles': ag['max_simultaneous_consoles']}
