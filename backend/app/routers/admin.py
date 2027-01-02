"""API administrativa. Autorização SEMPRE no servidor: operador < administrador < superadministrador.
Todas as mutações ficam no audit_logs (triggers) e ações sensíveis exigem justificativa."""
import csv
import io
from ipaddress import ip_address
import re
import time as time_mod
import uuid
from datetime import date, datetime, time, timedelta
from typing import Annotated, Literal

import psycopg
import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from psycopg.types.json import Jsonb
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr, StrictBool, StringConstraints, field_validator

from .. import turn
from ..config import settings
from ..core import security, timeutil
from ..core.db import all_, audit_event, insert, one, tx, update
from ..core.deps import Principal, require_role
from ..core.context import client_signed_var
from ..core.errors import AppError, bad_request, conflict, forbidden, not_found, too_many, unprocessable
from ..core.permissions import ADMIN_MENUS, action_key, is_allowed, menu_key, route_menu
from ..core.money import MONEY_SETTINGS, scrub_audit_row, scrub_money, scrub_support_money
from ..core.permissions import money_visible as _money_visible, owner_match_visible as _owner_match_visible
from ..services import connection_config, agent_capacity, console_power, game_offerings, maintenance, session_feedback, multiplayer
from ..gamebridge import METHODS, AdapterError, ConsoleRef, get_adapter, method_info
from ..services import forced_end, legal, notifications, owner_payouts, owner_settlements, payments, payout_reminder, preparation, recovery, refund_policy, scheduling, sessions, streamer_applications, streamer_terms, streamers, support, support_attachments
from ..services.connection_config import ConnectionIn
from ..services import deleted_identity, owners as owner_program
from ..services.consoles import console_ref, retire_console, retire_owner_consoles
from ..services.settings_store import DEFAULTS, PS5_SCREEN_LIMIT_MAX, get_settings, invalidate_settings_snapshots, settings_snapshot, without_settings_snapshot
from .common import DeleteIn, Number, SupportMessageIn, jsonable
from . import psn_accounts
from ..services import psapp_cleanup, psapp_flow, ps5_cloud, title_catalog, diagnostics
from ..services import catalog as catalog_service
from ..services import payment_config, stripe_accounts, stripe_balance, stripe_gateway, stripe_reconciliation, stripe_payouts, stripe_provider, stripe_splits, auth as auth_service

router = APIRouter(prefix='/admin', tags=['admin'])
OPERATOR = require_role('operator')
ADMIN = require_role('admin')
SUPER = require_role('superadmin')
SLUG_RE = re.compile(r'^[a-z0-9-]{2,80}$')


def _patch(conn, table: str, row_id, data: dict, allowed: set[str]) -> dict:
    data = {k: v for k, v in data.items() if k in allowed}
    row = update(conn, table, row_id, data)
    if not row:
        raise not_found()
    return row


def _future_paid(conn, console_id=None, assignment_id=None, start=None, end=None) -> list[dict]:
    q = "select id, code, user_id, starts_at, ends_at, status from reservations where status in ('pending_payment','confirmed','active') and ends_at > %s"
    params: list = [timeutil.now()]
    if console_id:
        q += ' and console_id=%s'
        params.append(console_id)
    if assignment_id:
        q += ' and assignment_id=%s'
        params.append(assignment_id)
    if start and end:
        q += ' and starts_at < %s and blocked_until > %s'
        params += [end, start]
    return all_(conn, q, params)


def _resolve_affected(conn, affected: list[dict], resolution: str | None, reason: str, actor: str) -> None:
    """Nunca cancela reserva paga silenciosamente: exige resolução explícita, notifica, reembolsa e audita."""
    if not affected:
        return
    if resolution != 'cancel_and_refund':
        raise conflict('affected_reservations', f'{len(affected)} reserva(s) de clientes seriam afetadas. Use a opção "reembolsar afetados" '
                       '(com justificativa) para cancelá-las com reembolso integral.',
                       reservations=[{'code': r['code'], 'starts_at': r['starts_at'].isoformat(), 'status': r['status']} for r in affected])
    if len(reason.strip()) < 5:
        raise unprocessable('reason_required', 'Informe a justificativa.')
    for r in affected:
        full = recovery.lock_reservation(conn, one(conn, 'select * from reservations where id=%s', (r['id'],)))
        s = one(conn, "select * from game_sessions where reservation_id=%s and status in ('ready','active')", (r['id'],))
        if s:
            sessions.end_session(conn, s, 'admin', automatic_multiplayer_refund=False)
        scheduling.release_reservation(conn, full, 'cancelled', f'Alteração operacional: {reason}', actor)
        pay, refundable = _refund_balance(conn, full)   # nunca devolve de novo o que já foi devolvido
        if refundable:
            payments.create_refund(conn, pay['id'], refundable, f'Alteração operacional: {reason}', actor, staff_message=True)
        notifications.notify(conn, str(r['user_id']), 'schedule_changed', {'codigo': r['code'], 'motivo': reason},
                             dedupe=f"schedule_changed:{r['id']}", link='/sessoes')
        audit_event(conn, 'reservation.cancelled_by_admin', 'reservations', r['id'], reason=reason)


# ================================================================== visão geral
def _remaining_refund(conn, payment):
    committed = conn.execute("""select coalesce(sum(amount_cents),0) n from refunds where payment_id=%s
                               and status in ('requested','processing','completed')""", (payment['id'],)).fetchone()['n']
    return max(0, payment['amount_cents'] - committed)


def _refund_balance(conn, r):
    """Pagamento e saldo devolvível da reserva; a reposição devolve pela venda original."""
    if r.get('rescheduled_from'):
        return refund_policy.balance(conn, r)
    pay = one(conn, "select * from payments where reservation_id=%s and status='approved' and not is_duplicate", (r['id'],))
    return (pay, _remaining_refund(conn, pay)) if pay else (None, 0)


@router.get('/turn-budget')
def turn_budget(p: Principal = Depends(ADMIN)):
    with tx() as conn:
        return turn.budget_status(conn)


@router.get('/stripe-balance')
def stripe_balance_status(p: Principal = Depends(SUPER)):
    """Card 687: saldo somente leitura do Stripe (modo teste) na Visão geral, restrito a superadmin."""
    with tx() as conn:
        payments_live = get_settings(conn).get('payments_live') is True
    return jsonable(stripe_balance.get_balance(payments_live=payments_live))


def _hide_money(p: Principal, rows: list[dict], *fields: str) -> list[dict]:
    """Card 503 (A2): quem não abre o Financeiro recebe as linhas sem os campos de dinheiro."""
    if not _money_visible(p):
        for row in rows:
            for field in fields:
                row.pop(field, None)
    return rows


def _scrub(p: Principal, data):
    """Card 503 (A2): resposta inteira sem dinheiro (chaves e texto) para quem não abre o Financeiro."""
    return data if _money_visible(p) else scrub_money(data)


def _require_money(p: Principal) -> None:
    """Card 503 (A2): tela que só existe para lidar com dinheiro exige o Financeiro."""
    if not _money_visible(p):
        raise forbidden('Esta área exige acesso ao Financeiro.')


@router.get('/overview')
def overview(month: str | None = Query(None, pattern=r'^\d{4}-\d{2}$'), view: Literal['real', 'test', 'unpaid'] = 'real', p: Principal = Depends(OPERATOR)):
    n = timeutil.now()
    today = timeutil.local(n).replace(hour=0, minute=0, second=0, microsecond=0)
    first = today.replace(day=1)
    if month:
        try:
            year, number = map(int, month.split('-'))
            first = first.replace(year=year, month=number)
        except ValueError:
            raise unprocessable('invalid_month', 'Informe um mês válido.')
        if first > today:
            raise unprocessable('invalid_month', 'Selecione o mês atual ou um anterior.')
    end = min(n, (first.replace(day=28) + timedelta(days=4)).replace(day=1))
    with tx() as conn:
        scope = _report_payment_scope('pm', view)
        reservation_scope = _report_reservation_scope('r', view)
        k = one(conn, f"""select
          (select count(*) from users where deleted_at is null) users_total,
          (select count(distinct user_id) from auth_sessions where revoked_at is null and last_seen_at > %s) users_online,
          (select count(*) from consoles where deleted_at is null) consoles_total,
          (select count(*) from consoles where deleted_at is null and is_published and status='online') consoles_available,
          (select count(distinct console_id) from game_sessions where status in ('ready','active')) consoles_busy,
          (select count(*) from consoles where deleted_at is null and status='maintenance') consoles_maintenance,
          (select count(*) from consoles where deleted_at is null and status in ('offline','degraded')) consoles_offline,
          (select count(*) from game_sessions where status in ('ready','active')) sessions_active,
          (select count(*) from queue_entries where status in ('next','waiting')) queue_waiting,
          (select coalesce(sum(pm.amount_cents),0) from payments pm where {scope} and pm.status='approved' and pm.approved_at >= %s) revenue_today,
          (select coalesce(sum(pm.amount_cents),0) from payments pm where {scope} and pm.status='approved' and pm.approved_at >= %s and pm.approved_at < %s) revenue_month,
          (select coalesce(sum(r.minutes),0) from reservations r where r.status in ('confirmed','active','completed','no_show') and r.confirmed_at >= %s and r.confirmed_at < %s and {reservation_scope}) minutes_sold_month,
          (select count(*) from payments pm where {scope} and pm.status in ('created','pending')) payments_pending,
          (select count(*) from service_incidents where resolved_at is null) incidents_open,
          (select count(*) from notification_deliveries where status='failed') deliveries_failed,
          (select count(*) from reservations where status='needs_resolution') reservations_needing_resolution,
          (select count(*) from cancellation_requests where status='requested') cancellation_requests_open""",
                (n - timedelta(minutes=15), today, first, end, first, end))
        util = all_(conn, f"""select c.name, coalesce(sum(extract(epoch from (least(r.ends_at,%s)-greatest(r.starts_at,%s))))/60,0)::int minutes
                             from consoles c join reservations r on r.console_id=c.id and r.status in ('active','completed','confirmed')
                               and r.starts_at < %s and r.ends_at > %s
                             where c.deleted_at is null and {reservation_scope} group by c.name order by c.name""", (end, first, end, first))
        top = all_(conn, f"""select g.title, count(r.id) reservations, coalesce(sum(pm.amount_cents),0) revenue_cents
                            from games g join reservations r on r.game_id=g.id and r.confirmed_at >= %s and r.confirmed_at < %s
                            left join payments pm on pm.reservation_id=r.id and pm.status='approved' and {scope}
                            where g.deleted_at is null and {reservation_scope} group by g.title order by 2 desc, g.title""", (first, end))
        alerts = all_(conn, '''select id, kind, description, started_at from service_incidents
                              where resolved_at is null and started_at >= %s and started_at < %s
                              order by started_at desc''', (first, end))
        tz = timeutil.TZ.key
        daily = all_(conn, f'''with days as (
                select generate_series(%s::date, (%s::timestamptz at time zone '{tz}')::date, interval '1 day')::date d)
              select days.d as "day",
                coalesce((select sum(pm.amount_cents) from payments pm where {scope} and status='approved'
                          and (approved_at at time zone '{tz}')::date = days.d), 0)::bigint revenue_cents,
                coalesce((select count(*) from reservations r where status in ('confirmed','active','completed','no_show')
                          and (confirmed_at at time zone '{tz}')::date = days.d and {reservation_scope}), 0)::int reservations,
                coalesce((select sum(minutes) from reservations r where status in ('confirmed','active','completed','no_show')
                          and (confirmed_at at time zone '{tz}')::date = days.d and {reservation_scope}), 0)::int minutes
              from days order by days.d''', (first.date(), end - timedelta(microseconds=1)))
        prev_first = (first - timedelta(days=1)).replace(day=1)
        prev = one(conn, f'''select coalesce(sum(amount_cents),0) revenue_cents from payments pm
                            where {scope} and status='approved' and approved_at >= %s and approved_at < %s''', (prev_first, first))
        player_counts = one(conn, f'''select
            (select count(*) from game_sessions s join reservations r on r.id=s.reservation_id
             where s.status in ('ready','active') and r.player_count=1) solo_active,
            (select count(*) from game_sessions s join reservations r on r.id=s.reservation_id
             where s.status in ('ready','active') and r.player_count=2) multiplayer_active,
            (select count(*) from game_sessions s join reservations r on r.id=s.reservation_id
             where s.contract_starts_at >= %s and s.contract_starts_at < %s and r.player_count=1 and {reservation_scope}) solo_month,
            (select count(*) from game_sessions s join reservations r on r.id=s.reservation_id
             where s.contract_starts_at >= %s and s.contract_starts_at < %s and r.player_count=2 and {reservation_scope}) multiplayer_month,
            (select coalesce(sum(pm.amount_cents),0) from payments pm join reservations r on r.id=pm.reservation_id
             where {scope} and pm.status='approved' and pm.approved_at >= %s and pm.approved_at < %s and r.player_count=1) solo_revenue_month,
            (select coalesce(sum(pm.amount_cents),0) from payments pm join reservations r on r.id=pm.reservation_id
             where {scope} and pm.status='approved' and pm.approved_at >= %s and pm.approved_at < %s and r.player_count=2) multiplayer_revenue_month''',
            (first, end, first, end, first, end, first, end))
        k.update(player_counts)
    # Card 503 (A2): sem acesso ao Financeiro, os valores em dinheiro nem saem da API.
    money_visible = _money_visible(p)
    if not money_visible:
        k.pop('revenue_today', None)
        k.pop('revenue_month', None)
        k.pop('solo_revenue_month', None)
        k.pop('multiplayer_revenue_month', None)
        for row in [*top, *daily]:
            row.pop('revenue_cents', None)
    return {'kpis': jsonable(k), 'utilization_month': jsonable(util), 'top_games_month': jsonable(top), 'alerts': _scrub(p, jsonable(alerts)),
            'daily': jsonable(daily), 'previous_revenue_month': prev['revenue_cents'] if money_visible else None,
            'money_visible': money_visible,
            'role': sorted(p.roles), 'period': f'{first.year:04d}-{first.month:02d}', 'view': view}


# ================================================================== jogos
class GameIn(BaseModel):
    slug: str
    title: str = Field(min_length=1, max_length=120)
    short_description: str = Field(default='', max_length=300)
    description: str = Field(default='', max_length=5000)
    cover_url: str | None = None
    banner_url: str | None = None
    trailer_url: str | None = None
    trailer_licensed: bool = False
    age_rating: str | None = None
    release_date: date | None = None
    requirements: str = ''
    status: str = 'draft'
    min_minutes: int = Field(default=10, ge=10)
    max_minutes: int = Field(default=120, ge=1)
    featured_manual: bool = False
    featured_rank: int | None = None
    image_rights_notes: str = ''
    stream_rights_allowed: bool = False
    is_coming_soon: bool = False
    platform_codes: list[str] = []
    genres: list[str] = []


GAME_FIELDS = {'slug', 'title', 'short_description', 'description', 'cover_url', 'banner_url', 'trailer_url', 'trailer_licensed',
               'age_rating', 'release_date', 'requirements', 'status', 'min_minutes', 'max_minutes', 'featured_manual',
               'featured_rank', 'image_rights_notes', 'stream_rights_allowed', 'is_coming_soon'}


def _set_game_relations(conn, game_id, platform_codes: list[str] | None, genres: list[str] | None) -> None:
    catalog_service.invalidate_after_commit(conn)
    if platform_codes is not None:
        plats = all_(conn, 'select id from platforms where code = any(%s)', (platform_codes,))
        if len(plats) != len(set(platform_codes)):
            raise unprocessable('invalid_platform', 'Plataforma inválida.')
        conn.execute('delete from game_platforms where game_id=%s and not (platform_id = any(%s))', (game_id, [x['id'] for x in plats]))
        for pl in plats:
            conn.execute('insert into game_platforms(game_id, platform_id) values (%s,%s) on conflict do nothing', (game_id, pl['id']))
    if genres is not None:
        ids = []
        for name in {g.strip() for g in genres if g.strip()}:
            slug = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')
            g = one(conn, 'insert into genres(slug, name) values (%s,%s) on conflict (slug) do update set name=genres.name returning id', (slug, name))
            ids.append(g['id'])
        conn.execute('delete from game_genres where game_id=%s and not (genre_id = any(%s))', (game_id, ids))
        for gid in ids:
            conn.execute('insert into game_genres(game_id, genre_id) values (%s,%s) on conflict do nothing', (game_id, gid))


def _game_view(conn, g: dict) -> dict:
    out = jsonable(g)
    out['platform_codes'] = [r['code'] for r in all_(conn, 'select p.code from game_platforms gp join platforms p on p.id=gp.platform_id where gp.game_id=%s', (g['id'],))]
    out['genres'] = [r['name'] for r in all_(conn, 'select ge.name from game_genres gg join genres ge on ge.id=gg.genre_id where gg.game_id=%s', (g['id'],))]
    return out


def _game_filter_facets(conn, game_ids: list) -> dict[str, dict[str, list[str]]]:
    if not game_ids:
        return {}
    rows = all_(
        conn,
        """select a.game_id::text as game_id,
                  c.name as console_name,
                  c.owner_user_id,
                  btrim(u.username) as owner_username
           from console_game_assignments a
           join consoles c on c.id = a.console_id
           left join users u on u.id = c.owner_user_id and u.deleted_at is null
           where a.game_id = any(%s::uuid[])
             and a.status in ('active', 'pending_review')
             and c.deleted_at is null
           order by c.name""",
        (game_ids,),
    )
    facets: dict[str, dict[str, list[str]]] = {}
    for r in rows:
        entry = facets.setdefault(r['game_id'], {'console_names': [], 'owner_names': []})
        cname = r.get('console_name')
        if cname and cname not in entry['console_names']:
            entry['console_names'].append(cname)
        owner = scheduling.console_owner_label(r)
        if owner and owner not in entry['owner_names']:
            entry['owner_names'].append(owner)
    return facets


def _games_only_on_deleted_consoles(conn) -> set[str]:
    """Jogos cujo console foi excluído e que não estão em nenhum outro console ativo. Somente leitura:
    vínculos, reservas, sessões e pagamentos continuam gravados. Vínculo desfeito antes (cancelled) não conta,
    e jogo "Em breve" continua listado porque segue público no catálogo."""
    rows = all_(conn, """select distinct a.game_id::text as game_id from console_game_assignments a
        join consoles c on c.id = a.console_id and c.deleted_at is not null
        join games g on g.id = a.game_id and not coalesce(g.is_coming_soon, false)
        where a.status <> 'cancelled' and not exists (select 1 from console_game_assignments o join consoles oc on oc.id = o.console_id
            where o.game_id = a.game_id and o.status in ('active', 'pending_review') and oc.deleted_at is null)""")
    return {r['game_id'] for r in rows}


def _owner_game_snapshot(conn, game: dict) -> dict:
    snapshot = _game_view(conn, game)
    snapshot['genres'].sort()
    snapshot['platform_codes'].sort()
    return snapshot


def _check_owner_game_exclusive(conn, game_id, console_id) -> None:
    # O lock FOR UPDATE no jogo serializa edição/decisão/exclusão com novos vínculos (FK).
    if one(conn, '''select 1 from consoles c where c.id<>%s and c.deleted_at is null and (
                     exists (select 1 from console_game_assignments a where a.console_id=c.id
                             and a.game_id=%s and a.status in ('active','pending_review'))
                     or exists (select 1 from game_launch_scripts s where s.console_id=c.id and s.game_id=%s))''',
           (console_id, game_id, game_id)):
        raise conflict('game_in_use', 'Este jogo é usado em outro console. Peça à equipe para revisar o cadastro.')


@router.get('/owner-reviews/game-changes')
def owner_game_changes(p: Principal = Depends(ADMIN)):
    with tx() as conn:
        return jsonable(all_(conn, '''select r.game_id, r.revision_id, r.submitted_at, r.before_data as before,
                                      r.after_data as after, g.title, c.name console_name
                                      from owner_game_revisions r join games g on g.id=r.game_id
                                      join consoles c on c.id=r.console_id
                                      where r.status='pending' and g.deleted_at is null and c.deleted_at is null
                                      order by r.submitted_at'''))


class OwnerGameDecisionIn(BaseModel):
    revision_id: uuid.UUID
    approve: StrictBool
    notes: str = Field(default='', max_length=2000)


@router.post('/owner-reviews/game-changes/{gid}/decision')
def decide_owner_game_change(gid: uuid.UUID, body: OwnerGameDecisionIn, p: Principal = Depends(ADMIN)):
    if not body.approve and len(body.notes.strip()) < 5:
        raise unprocessable('notes_required', 'Explique ao proprietário o que precisa ser ajustado.')
    with tx(p.user_id) as conn:
        proposed = one(conn, 'select console_id from owner_game_revisions where game_id=%s', (gid,))
        if not proposed:
            raise not_found()
        # Mesma ordem de locks da edição/exclusão: console, jogo, proposta.
        c = one(conn, 'select * from consoles where id=%s and deleted_at is null for update', (proposed['console_id'],))
        g = one(conn, 'select * from games where id=%s and deleted_at is null for update', (gid,))
        if not g:
            raise not_found()
        r = one(conn, 'select * from owner_game_revisions where game_id=%s for update', (gid,))
        if (not r or r['status'] != 'pending' or r['revision_id'] != body.revision_id
                or r['console_id'] != proposed['console_id']):
            raise conflict('revision_changed', 'A proposta mudou ou já foi decidida. Atualize a conferência.')
        if not c or c['owner_user_id'] != r['owner_user_id'] or g['created_by'] != r['owner_user_id']:
            raise conflict('game_owner_changed', 'O vínculo do proprietário mudou. Atualize a conferência.')
        if body.approve:
            _check_owner_game_exclusive(conn, gid, r['console_id'])
            if g['status'] != 'published' or _owner_game_snapshot(conn, g) != r['before_data']:
                raise conflict('game_changed', 'O cadastro aprovado mudou. O proprietário precisa reenviar a edição.')
            data = {k: v for k, v in r['after_data'].items() if k in OWNER_GAME_METADATA}
            scheduling.validate_booking_minutes(data.get('min_minutes', g['min_minutes']))
            update(conn, 'games', gid, {**data, 'updated_by': p.user_id})
            _set_game_relations(conn, gid, None, r['after_data']['genres'])
        status = 'approved' if body.approve else 'rejected'
        reviewed_at = timeutil.now()
        notes = body.notes.strip()
        update(conn, 'owner_game_revisions', r['id'], {'status': status, 'notes': notes,
               'reviewed_at': reviewed_at, 'reviewed_by': p.user_id})
        audit_event(conn, 'owner.game_edit_' + status, 'games', gid, reason=notes,
                    details={'revision_id': str(r['revision_id']), 'before': r['before_data'], 'after': r['after_data']})
        notifications.notify(
            conn, str(r['owner_user_id']), 'owner_game_review',
            {
                'jogo': g['title'],
                'console': c['name'],
                'resultado': 'aprovada' if body.approve else 'recusada',
                'quando': timeutil.fmt(reviewed_at),
                'mensagem': 'A alteração foi aprovada.' if body.approve else notes,
                'rotulo_motivo': 'Situação' if body.approve else 'Motivo da recusa',
                'motivo': 'Alteração aplicada ao cadastro do jogo.' if body.approve else notes,
                'proximos_passos': (
                    'A alteração foi aplicada e já está valendo no catálogo. Acompanhe seus jogos no portal do proprietário.'
                    if body.approve else
                    'O cadastro aprovado continua valendo. Você pode ajustar a proposta e reenviar para análise no portal do proprietário.'
                ),
            },
            dedupe=f'owner_game_review:{r["revision_id"]}:{status}', link='/proprietario',
        )
        return {'status': status}


OWNER_GAME_METADATA = {
    'short_description', 'description', 'cover_url', 'banner_url', 'trailer_url',
    'age_rating', 'release_date', 'requirements', 'min_minutes', 'max_minutes', 'image_rights_notes',
}


@router.post('/games/title-catalog/sync')
def sync_title_catalog(p: Principal = Depends(SUPER)):
    security.rate_limit('title_catalog_sync', limit=1, window_seconds=300)
    summary = title_catalog.sync_catalog(actor_id=p.user_id)
    with tx(p.user_id) as conn:
        audit_event(conn, 'game.title_catalog_sync_requested', 'game_title_catalog', details=summary)
    return summary


@router.get('/games/title-catalog/status')
def title_catalog_status(p: Principal = Depends(OPERATOR)):
    # Última atualização gravada, manual ou semanal; a tentativa pode ter terminado incompleta.
    with tx() as conn:
        last = one(conn, "select occurred_at, details->>'error' error from audit_logs "
                         "where action='game.title_catalog_sync' order by occurred_at desc limit 1")
    return {'last_sync_at': last['occurred_at'] if last else None,
            'complete': not last['error'] if last else None}


def resolve_title_metadata(
    *,
    user_id,
    title: str | None = None,
    name: str | None = None,
    external_id: str | None = None,
    code: str | None = None,
    source: str | None = None,
    platform: str | None = None,
):
    clean_source = (source or 'igdb').strip().lower()
    if clean_source != 'igdb':
        raise unprocessable('unsupported_source', 'Preenchimento automático disponível apenas via IGDB.')
    clean_plat = (platform or '').strip().upper()
    if clean_plat and clean_plat not in ('PS4', 'PS5'):
        raise unprocessable('invalid_platform', 'Plataforma deve ser PS4 ou PS5.')
    clean_title = ' '.join((title or name or '').split())
    clean_ext = (external_id or '').strip()
    raw_code = (code or '').strip()
    clean_code = ''
    if raw_code:
        from ..services.psapp_inventory import normalize_code
        clean_code = normalize_code(raw_code)
        if not clean_code:
            raise unprocessable('invalid_code', 'Código de jogo PlayStation inválido.')
    if not clean_ext and not clean_title and not clean_code:
        raise unprocessable('validation_error', 'Informe o título, código ou external_id do jogo.')
    if clean_ext and not re.fullmatch(r'\d{1,20}', clean_ext):
        raise unprocessable('invalid_external_id', 'Identificador externo inválido para o IGDB.')

    security.rate_limit(f'title_metadata:{user_id}', limit=30, window_seconds=60)

    if clean_code:
        detected_name = None
        if not clean_title:
            with tx() as conn:
                det_row = one(
                    conn,
                    """select title_name from game_launch_scripts
                       where title_id=%s and detected_by is not null and detection_approved_at is not null
                         and coalesce(title_name, '') <> ''
                       order by updated_at desc limit 1""",
                    (clean_code,),
                )
                if det_row:
                    detected_name = str(det_row['title_name'] or '')

        def _catalog_lookup(resolved_title: str, plat: str) -> str | None:
            with tx() as conn:
                return title_catalog.lookup_igdb_external_id(conn, resolved_title, plat)

        meta = title_catalog.fetch_metadata_by_code(
            clean_code,
            detected_name=detected_name,
            catalog_lookup=_catalog_lookup,
            title_hint=clean_title or None,
            platform=clean_plat or None,
        )
        if not meta:
            return {'found': False, 'code': clean_code, 'source': 'igdb', 'title': clean_title}
        with tx() as conn:
            meta['slug'] = title_catalog.unique_game_slug(
                conn,
                meta.get('title') or meta.get('igdb_name') or clean_title,
                fallback=clean_code.lower(),
            )
        return meta

    resolved_ext = clean_ext
    if not resolved_ext and clean_title:
        with tx() as conn:
            resolved_ext = title_catalog.lookup_igdb_external_id(conn, clean_title, clean_plat) or ''

    try:
        meta = title_catalog.fetch_igdb_metadata(
            external_id=resolved_ext or None,
            title=clean_title or None,
            platform=clean_plat or None,
        )
    except title_catalog.CatalogError as exc:
        code = str(exc)
        if code == 'external_rate_limited':
            raise too_many('Limite de consultas ao IGDB atingido. Aguarde um momento ou preencha manualmente.')
        if code == 'credentials_missing':
            raise AppError(503, 'credentials_missing', 'Integração com o IGDB não configurada neste ambiente.')
        if code in ('external_rejected', 'external_invalid_response'):
            raise AppError(502, 'external_unavailable', 'Resposta inválida ou recusada pelo IGDB. Preencha manualmente.')
        if code in ('invalid_external_id', 'invalid_title'):
            raise unprocessable('validation_error', 'Parâmetros inválidos para consulta no IGDB.')
        raise AppError(503, 'external_unavailable', 'Não foi possível consultar o IGDB agora. Tente novamente ou preencha manualmente.')

    if not meta:
        return {'found': False, 'source': 'igdb', 'title': clean_title}

    with tx() as conn:
        meta['slug'] = title_catalog.unique_game_slug(
            conn,
            meta.get('title') or meta.get('igdb_name') or clean_title,
            fallback=f"jogo-{meta['external_id']}",
        )
    return meta


@router.get('/games/title-metadata')
def title_metadata(
    title: str | None = Query(None, max_length=200),
    name: str | None = Query(None, max_length=200),
    external_id: str | None = Query(None, max_length=200),
    code: str | None = Query(None, max_length=20),
    source: str | None = Query(None, max_length=20),
    platform: str | None = Query(None, max_length=20),
    p: Principal = Depends(ADMIN),
):
    return resolve_title_metadata(
        user_id=p.user_id,
        title=title,
        name=name,
        external_id=external_id,
        code=code,
        source=source,
        platform=platform,
    )


@router.get('/games')
def list_games(p: Principal = Depends(OPERATOR), include_deleted: bool = False):
    with tx() as conn:
        rows = all_(conn, 'select * from games ' + ('' if include_deleted else 'where deleted_at is null ') + 'order by title')
        facets = _game_filter_facets(conn, [g['id'] for g in rows])
        removed = _games_only_on_deleted_consoles(conn)
        return [
            {
                **_game_view(conn, g),
                'console_names': facets.get(str(g['id']), {}).get('console_names', []),
                'owner_names': facets.get(str(g['id']), {}).get('owner_names', []),
                'console_removed': str(g['id']) in removed,
            }
            for g in rows
        ]


@router.post('/games', status_code=201)
def create_game(body: GameIn, p: Principal = Depends(ADMIN)):
    if body.max_minutes < body.min_minutes:
        raise unprocessable('validation_error', 'A duração máxima deve ser igual ou maior que a mínima.')
    if not SLUG_RE.match(body.slug):
        raise unprocessable('validation_error', 'Slug inválido (use letras minúsculas, números e hífen).')
    if body.status == 'published':
        raise unprocessable('validation_error', 'Cadastre como rascunho e publique após configurar licença e pacotes.')
    with tx() as conn:
        if one(conn, 'select 1 from games where slug=%s', (body.slug,)):
            raise conflict('slug_taken', 'Já existe um jogo com este slug.')
        data = {k: v for k, v in body.model_dump().items() if k in GAME_FIELDS}
        g = insert(conn, 'games', {**data, 'created_by': p.user_id, 'updated_by': p.user_id})
        _set_game_relations(conn, g['id'], body.platform_codes, body.genres)
        return _game_view(conn, g)


@router.get('/games/{gid}')
def get_game(gid: uuid.UUID, p: Principal = Depends(OPERATOR)):
    with tx() as conn:
        g = one(conn, 'select * from games where id=%s', (gid,))
        if not g:
            raise not_found()
        return _game_view(conn, g)


@router.patch('/games/{gid}')
def patch_game(gid: uuid.UUID, body: dict, p: Principal = Depends(ADMIN)):
    with tx() as conn:
        g = one(conn, 'select * from games where id=%s and deleted_at is null for update', (gid,))
        if not g:
            raise not_found()
        low = body.get('min_minutes', g['min_minutes'])
        scheduling.validate_booking_minutes(low)
        high = body.get('max_minutes', g['max_minutes'])
        if type(low) is not int or type(high) is not int or not 1 <= low <= high:
            raise unprocessable('validation_error', 'Informe durações inteiras positivas, com a máxima igual ou maior que a mínima.')
        if 'slug' in body and not SLUG_RE.match(str(body['slug'])):
            raise unprocessable('validation_error', 'Slug inválido.')
        if body.get('status') == 'published':
            if not all_(conn, 'select 1 from game_platforms where game_id=%s', (gid,)) and not body.get('platform_codes'):
                raise unprocessable('validation_error', 'Informe ao menos uma plataforma antes de publicar.')
        if body.get('status') in ('unpublished', 'archived') and _future_paid_for_game(conn, gid) and body.get('resolution') != 'keep_existing':
            raise conflict('affected_reservations', 'Há reservas futuras deste jogo. Envie resolution="keep_existing" para despublicar '
                           'mantendo as reservas existentes (novas vendas serão bloqueadas).')
        row = _patch(conn, 'games', gid, {**body, 'updated_by': p.user_id}, GAME_FIELDS | {'updated_by'})
        _set_game_relations(conn, gid, body.get('platform_codes'), body.get('genres'))
        return _game_view(conn, row)


def _future_paid_for_game(conn, gid) -> list:
    return all_(conn, "select id from reservations where game_id=%s and status in ('pending_payment','confirmed','active') and ends_at > %s",
                (gid, timeutil.now()))


class LicenseIn(BaseModel):
    status: str
    doc_url: str | None = None
    notes: str = Field(default='', max_length=2000)


@router.post('/games/{gid}/license')
def set_license(gid: uuid.UUID, body: LicenseIn, p: Principal = Depends(ADMIN)):
    if body.status not in ('not_verified', 'pending', 'authorized', 'denied'):
        raise unprocessable('validation_error', 'Situação inválida.')
    if body.status == 'authorized' and not body.doc_url:
        raise unprocessable('doc_required', 'Anexe a documentação de autorização comercial (URL do documento).')
    with tx() as conn:
        row = _patch(conn, 'games', gid, {'commercial_license_status': body.status, 'commercial_license_doc_url': body.doc_url,
                                          'commercial_license_notes': body.notes, 'license_verified_by': p.user_id,
                                          'license_verified_at': timeutil.now()},
                     {'commercial_license_status', 'commercial_license_doc_url', 'commercial_license_notes', 'license_verified_by', 'license_verified_at'})
        audit_event(conn, 'game.license_changed', 'games', gid, reason=body.notes, details={'status': body.status})
        return _game_view(conn, row)


@router.delete('/games/{gid}')
def delete_game(gid: uuid.UUID, body: DeleteIn, p: Principal = Depends(ADMIN)):
    with tx() as conn:
        if not one(conn, 'select id from games where id=%s and deleted_at is null for update', (gid,)):
            raise not_found()
        if _future_paid_for_game(conn, gid):
            raise conflict('has_reservations', 'Não é possível excluir: há reservas futuras deste jogo.')
        conn.execute("update games set deleted_at=%s, status='archived' where id=%s", (timeutil.now(), gid))
        catalog_service.invalidate_after_commit(conn)
        conn.execute("update console_game_assignments set status='archived' where game_id=%s and status='active' and starts_at > %s", (gid, timeutil.now()))
        audit_event(conn, 'game.deleted', 'games', gid, reason=body.reason)
    return {'ok': True}


# ================================================================== plataformas / agentes / dispositivos
@router.get('/platforms')
def platforms(p: Principal = Depends(OPERATOR)):
    with tx() as conn:
        return jsonable(all_(conn, 'select * from platforms order by name'))


@router.get('/connection-methods')
def connection_methods(platform: str | None = None, p: Principal = Depends(OPERATOR)):
    """Matriz de compatibilidade: indica o que é APLICÁVEL, não o que está garantido."""
    out = []
    for m in METHODS:
        item = dict(m)
        item['applicable'] = platform is None or not m['platforms'] or platform in m['platforms']
        item['operational'] = get_adapter(m['method']).operational if m['method'] != 'unconfigured' else False
        out.append(item)
    return out


class AgentIn(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    host_name: str = Field(min_length=1, max_length=120)
    description: str = ''
    location: str = ''
    endpoint_url: str | None = None
    is_simulated: bool = False
    cpu_limit_pct: int | None = None
    ram_limit_mb: int | None = None
    network_limit_mbps: int | None = None
    max_simultaneous_consoles: int = Field(default=4, ge=1, le=2147483647, strict=True)


@router.get('/agents')
def agents(p: Principal = Depends(OPERATOR)):
    with tx() as conn:
        rows = all_(conn, '''select id, name, host_name, description, location, agent_version, endpoint_url, status, is_simulated,
                                    last_heartbeat_at, cpu_limit_pct, ram_limit_mb, network_limit_mbps, created_at, available_to_owners, max_simultaneous_consoles,
                                    credential_hash is not null has_credential, outbound_token_enc is not null has_outbound_token
                             from console_agents order by name''')
        for row in rows:
            row['occupancy'] = agent_capacity.report(conn, row['id'], row['max_simultaneous_consoles'], offers_only=True)
            totals = one(conn, f'''select count(distinct c.id) as linked,
                count(distinct s.id) filter (where s.status='active') as sessions
                from consoles c left join console_connection_configs cfg on cfg.console_id=c.id
                left join game_sessions s on s.console_id=c.id and s.status='active'
                where c.deleted_at is null and c.status <> 'disabled'
                and {agent_capacity.AGENT_OF_CONSOLE}=%s''', (row['id'],))
            row['linked_consoles'] = totals['linked']
            row['active_sessions'] = totals['sessions']
    return jsonable(rows)


@router.get('/agents/{aid}/capacity-report')
def agent_capacity_report(aid: uuid.UUID, p: Principal = Depends(ADMIN)):
    with tx() as conn:
        agent = one(conn, 'select max_simultaneous_consoles capacity from console_agents where id=%s', (aid,))
        if not agent:
            raise not_found()
        return jsonable(agent_capacity.recent_usage(conn, aid, agent['capacity']))


@router.get('/agent-capacity/rejections')
def capacity_rejections(p: Principal = Depends(ADMIN)):
    with tx() as conn:
        return jsonable(all_(conn, '''
            select occurred_at, actor_user_id, details from audit_logs
            where action='agent.capacity_rejected' order by occurred_at desc limit 500
        '''))


@router.get('/owner-reviews/{cid}/agent-capacity')
def review_agent_capacity(cid: uuid.UUID, p: Principal = Depends(ADMIN)):
    with tx() as conn:
        candidate = one(conn, 'select id, code from consoles where id=%s and owner_user_id is not null and deleted_at is null', (cid,))
        if not candidate:
            raise not_found()
        rows = all_(conn, 'select id, name, max_simultaneous_consoles from console_agents order by name')
        for row in rows:
            capacity = row['max_simultaneous_consoles']
            before = agent_capacity.report(conn, row['id'], capacity, offers_only=True)
            row['peak'] = before['peak']
            now = timeutil.now()
            row['suggestions'] = agent_capacity.free_bands(before, now, now + timedelta(days=7))[:5]
            projected = agent_capacity.report(conn, row['id'], capacity, candidate=cid, offers_only=True)
            row['projected_peak'] = projected['peak']
            row['conflicts'] = list(agent_capacity.added_conflicts(projected, before))
            projected_offers = projected
            row['candidate_bands'] = agent_capacity.candidate_offer_bands(projected_offers, candidate['code'])
            row['worst_free'] = min((capacity - band['offered'] for band in row['candidate_bands']), default=None)
            linked = one(conn, f'''select count(*) as count from consoles c
                left join console_connection_configs cfg on cfg.console_id=c.id
                where c.deleted_at is null and c.status <> 'disabled' and c.id<>%s
                and {agent_capacity.AGENT_OF_CONSOLE}=%s''', (cid, row['id']))
            row['linked_consoles'] = linked['count']
        return jsonable(rows)


def _check_agent_endpoint(url: str | None) -> None:
    if not url:
        return
    from ..core.endpoint_http import validate_endpoint
    try:
        validate_endpoint(url, agent=True)
    except ValueError:
        raise unprocessable('validation_error', 'Endpoint do agente bloqueado pela política de saída. '
                            'Para um agente interno autorizado, configure a origem exata (esquema, host e porta) '
                            'e seu IP/CIDR em AGENT_ENDPOINT_ALLOWLIST no ambiente do backend. '
                            'Consulte backend/docs/CONF05_ROLLOUT.md.') from None


@router.post('/agents', status_code=201)
def create_agent(body: AgentIn, p: Principal = Depends(ADMIN)):
    _check_agent_endpoint(body.endpoint_url)
    inbound, outbound = security.new_token(), security.new_token()
    with tx() as conn:
        row = insert(conn, 'console_agents', {**body.model_dump(), 'credential_hash': security.sha256(inbound),
                                              'outbound_token_enc': security.encrypt(outbound),
                                              'status': 'online' if body.is_simulated else 'unknown'})
    return {'id': str(row['id']), 'agent_token': inbound, 'api_to_agent_token': outbound,
            'message': 'Guarde os tokens no cofre de segredos do agente agora. Eles não serão exibidos novamente.'}


@router.patch('/agents/{aid}')
def patch_agent(aid: uuid.UUID, body: dict, p: Principal = Depends(ADMIN)):
    _check_agent_endpoint(str(body['endpoint_url']) if body.get('endpoint_url') else None)
    with tx() as conn:
        if 'max_simultaneous_consoles' in body:
            capacity = body['max_simultaneous_consoles']
            if type(capacity) is not int or not 1 <= capacity <= 2147483647:
                raise unprocessable('validation_error', 'Informe uma capacidade inteira de pelo menos 1.',
                                    fields={'max_simultaneous_consoles': 'Informe um inteiro maior ou igual a 1.'})
            current = agent_capacity.lock_agent(conn, aid)
            if capacity < current:
                agent_capacity.validate(conn, aid, capacity=capacity)
        row = _patch(conn, 'console_agents', aid, body, {'max_simultaneous_consoles', 'name', 'host_name', 'description', 'location', 'endpoint_url',
                                                         'cpu_limit_pct', 'ram_limit_mb', 'network_limit_mbps', 'available_to_owners'})
    row.pop('credential_hash', None)
    row.pop('outbound_token_enc', None)
    return jsonable(row)


class AgentDeleteIn(DeleteIn):
    password: SecretStr = Field(min_length=1, max_length=1024)


@router.delete('/agents/{aid}')
def delete_agent(aid: uuid.UUID, body: AgentDeleteIn, p: Principal = Depends(ADMIN)):
    security.rate_limit(f'agent_delete_password:{p.user_id}', 8, 900)
    try:
        with tx(p.user_id) as conn:
            user = one(conn, 'select password_hash from users where id=%s', (p.user_id,))
            if not user or not security.verify_password(user['password_hash'], body.password.get_secret_value()):
                raise forbidden('Senha incorreta. Confirme a senha da sua conta para excluir o agente.')
            if not conn.execute('delete from console_agents where id=%s', (aid,)).rowcount:
                raise not_found('Agente não encontrado.')
            audit_event(conn, 'agent.deleted', 'console_agents', aid, reason=body.reason)
    except psycopg.errors.ForeignKeyViolation:
        raise conflict('agent_in_use', 'Desvincule os consoles, dispositivos e contas deste agente antes de excluir.')
    return {'ok': True}


@router.post('/agents/{aid}/rotate-credentials')
def rotate_agent(aid: uuid.UUID, p: Principal = Depends(ADMIN)):
    inbound, outbound = security.new_token(), security.new_token()
    with tx() as conn:
        _patch(conn, 'console_agents', aid, {
            'credential_hash': security.sha256(inbound),
            'outbound_token_enc': security.encrypt(outbound),
            'status': 'unknown',
            'last_heartbeat_at': None,
        }, {'credential_hash', 'outbound_token_enc', 'status', 'last_heartbeat_at'})
        audit_event(conn, 'agent.credentials_rotated', 'console_agents', aid)
    return {'agent_token': inbound, 'api_to_agent_token': outbound}


class CloudOrphanRemoveIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    source: Literal['agent_config', 'db_binding']
    key: str = Field(min_length=1, max_length=200)
    confirm_key: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=10, max_length=500)


@router.get('/agents/{aid}/cloud-orphans')
def list_agent_cloud_orphans(aid: uuid.UUID, p: Principal = Depends(ADMIN)):
    return jsonable(ps5_cloud.list_orphans(aid))


@router.post('/agents/{aid}/cloud-orphans/remove')
def remove_agent_cloud_orphan(aid: uuid.UUID, body: CloudOrphanRemoveIn, p: Principal = Depends(ADMIN)):
    return jsonable(ps5_cloud.remove_orphan(aid, body.source, body.key, body.confirm_key, body.reason, p))


class CaptureIn(BaseModel):
    agent_id: uuid.UUID
    manufacturer: str
    model: str
    device_identifier: str
    input_port: str = 'HDMI-1'
    supports_simultaneous_inputs: bool = False
    max_resolution: str = '1080p'
    max_fps: int = 60
    notes: str = ''


class ControlIn(BaseModel):
    agent_id: uuid.UUID
    adapter_type: str
    manufacturer: str = ''
    model: str = ''
    identifier: str
    mapping_profile: dict = {}
    authorized: bool = False
    notes: str = ''


@router.get('/capture-devices')
def capture_devices(p: Principal = Depends(OPERATOR)):
    with tx() as conn:
        return jsonable(all_(conn, '''select d.*, a.name agent_name, cfg.console_id used_by_console
                                      from capture_devices d join console_agents a on a.id=d.agent_id
                                      left join console_connection_configs cfg on cfg.capture_device_id=d.id order by a.name, d.input_port'''))


@router.post('/capture-devices', status_code=201)
def create_capture(body: CaptureIn, p: Principal = Depends(ADMIN)):
    try:
        with tx() as conn:
            if body.input_port != 'HDMI-1':
                multi = one(conn, 'select bool_or(supports_simultaneous_inputs) ok from capture_devices where agent_id=%s and device_identifier=%s',
                            (body.agent_id, body.device_identifier))
                if multi and multi['ok'] is False:
                    raise unprocessable('not_simultaneous', 'Este dispositivo não captura entradas simultaneamente; cada console exige captura independente.')
            return jsonable(insert(conn, 'capture_devices', body.model_dump()))
    except psycopg.errors.UniqueViolation:
        raise conflict('duplicate_device', 'Esta entrada de captura já está cadastrada neste agente.')


@router.patch('/capture-devices/{device_id}')
def patch_capture_devices(device_id: uuid.UUID, body: CaptureIn, p: Principal = Depends(ADMIN)):
    try:
        with tx() as conn:
            if not one(conn, 'select 1 from capture_devices where id=%s for update', (device_id,)):
                raise not_found('Dispositivo não encontrado.')
            if one(conn, 'select 1 from console_connection_configs where capture_device_id=%s', (device_id,)):
                raise conflict('in_use', 'Desvincule o dispositivo do console antes de editar.')
            if one(conn, '''
                select 1 from capture_devices where agent_id=%s and device_identifier=%s and id<>%s
                  and (not supports_simultaneous_inputs or not %s)
            ''', (body.agent_id, body.device_identifier, device_id, body.supports_simultaneous_inputs)):
                raise unprocessable('not_simultaneous', 'O dispositivo precisa suportar captura simultânea para usar entradas adicionais.')
            data = body.model_dump(include={'agent_id', 'device_identifier', 'input_port', 'manufacturer', 'model', 'supports_simultaneous_inputs'})
            return jsonable(_patch(conn, 'capture_devices', device_id, data, set(data)))
    except psycopg.errors.UniqueViolation:
        raise conflict('duplicate_device', 'O identificador já está cadastrado para este agente.')
    except psycopg.errors.ForeignKeyViolation:
        raise unprocessable('invalid_agent', 'Selecione um agente válido.')
    except psycopg.errors.CheckViolation:
        raise unprocessable('validation_error', 'Verifique os dados do dispositivo.')


@router.delete('/capture-devices/{did}')
def delete_capture(did: uuid.UUID, body: DeleteIn, p: Principal = Depends(ADMIN)):
    with tx() as conn:
        if one(conn, 'select 1 from console_connection_configs where capture_device_id=%s', (did,)):
            raise conflict('in_use', 'Capturadora vinculada a um console.')
        if not conn.execute('delete from capture_devices where id=%s', (did,)).rowcount:
            raise not_found()
        audit_event(conn, 'capture_device.deleted', 'capture_devices', did, reason=body.reason)
    return {'ok': True}


@router.get('/control-adapters')
def control_adapters(p: Principal = Depends(OPERATOR)):
    with tx() as conn:
        return jsonable(all_(conn, '''select ca.*, a.name agent_name, cfg.console_id used_by_console from control_adapters ca
                                      join console_agents a on a.id=ca.agent_id
                                      left join console_connection_configs cfg on cfg.control_adapter_id=ca.id order by a.name'''))


@router.post('/control-adapters', status_code=201)
def create_control(body: ControlIn, p: Principal = Depends(ADMIN)):
    try:
        with tx() as conn:
            d = body.model_dump()
            d['mapping_profile'] = Jsonb(d['mapping_profile'])
            return jsonable(insert(conn, 'control_adapters', d))
    except psycopg.errors.UniqueViolation:
        raise conflict('duplicate_adapter', 'Identificador já cadastrado neste agente.')
    except psycopg.errors.CheckViolation:
        raise unprocessable('validation_error', 'Tipo de adaptador inválido.')


@router.patch('/control-adapters/{device_id}')
def patch_control_adapters(device_id: uuid.UUID, body: ControlIn, p: Principal = Depends(ADMIN)):
    try:
        with tx() as conn:
            if not one(conn, 'select 1 from control_adapters where id=%s for update', (device_id,)):
                raise not_found('Dispositivo não encontrado.')
            if one(conn, 'select 1 from console_connection_configs where control_adapter_id=%s', (device_id,)):
                raise conflict('in_use', 'Desvincule o dispositivo do console antes de editar.')
            data = body.model_dump(include={'adapter_type', 'agent_id', 'authorized', 'identifier', 'manufacturer', 'model'})
            return jsonable(_patch(conn, 'control_adapters', device_id, data, set(data)))
    except psycopg.errors.UniqueViolation:
        raise conflict('duplicate_device', 'O identificador já está cadastrado para este agente.')
    except psycopg.errors.ForeignKeyViolation:
        raise unprocessable('invalid_agent', 'Selecione um agente válido.')
    except psycopg.errors.CheckViolation:
        raise unprocessable('validation_error', 'Verifique os dados do dispositivo.')


@router.delete('/control-adapters/{cid}')
def delete_control(cid: uuid.UUID, body: DeleteIn, p: Principal = Depends(ADMIN)):
    with tx() as conn:
        if one(conn, 'select 1 from console_connection_configs where control_adapter_id=%s', (cid,)):
            raise conflict('in_use', 'Adaptador vinculado a um console.')
        if not conn.execute('delete from control_adapters where id=%s', (cid,)).rowcount:
            raise not_found()
        audit_event(conn, 'control_adapter.deleted', 'control_adapters', cid, reason=body.reason)
    return {'ok': True}


# ================================================================== consoles
class ConsoleIn(BaseModel):
    code: str
    name: str = Field(min_length=2, max_length=60)
    platform_code: str
    manufacturer: str = ''
    model: str = ''
    serial_number: str | None = None
    description: str = ''
    location: str = ''
    notes: str = ''


CONSOLE_FIELDS = {'code', 'name', 'manufacturer', 'model', 'serial_number', 'description', 'location', 'notes', 'updated_by'}


def _console_view(conn, c: dict) -> dict:
    out = jsonable(c)
    out['publication_games'] = game_offerings.publication_games(conn, c['id'])
    owner = one(conn, 'select btrim(username) username from users where id=%s and deleted_at is null',
                (c['owner_user_id'],)) if c.get('owner_user_id') else None
    out['owner_name'] = owner['username'] if owner else None
    out['owner_active'] = owner_program.is_active_owner(conn, c.get('owner_user_id'))
    cfg = one(conn, '''select cfg.*, ag.name agent_name from console_connection_configs cfg
                       left join console_agents ag on ag.id=cfg.agent_id where cfg.console_id=%s''', (c['id'],))
    out['platform_code'] = one(conn, 'select code from platforms where id=%s', (c['platform_id'],))['code']
    out['connection'] = jsonable(cfg)
    if cfg:
        out['connection'].pop('ps5_cloud_binding_id', None)
        if cfg.get('ps5_selection_id'):
            out['connection'].pop('ps5_selection_id', None)
            out['connection'].update(jsonable(connection_config.ps5_selection.selection_summary(
                conn, c['id'], cfg['ps5_selection_id'], cfg.get('psn_account_id'))))
        info = method_info(cfg['method'])
        out['connection']['method_label'] = info['label'] if info else cfg['method']
    out.pop('owner_ps5_cloud_binding_id', None)
    if out.get('owner_pending'):  # card 503 (A2): a tarifa proposta é vista só na Aprovação, com o Financeiro
        out['owner_pending'] = {k: v for k, v in out['owner_pending'].items() if k != 'rate'}
    out['tests'] = jsonable(all_(conn, '''
        select id, test_type,
          case when test_type='controls' and metrics->>'control_result'='inconclusive'
               then 'inconclusive' else result end result,
          simulated, message, run_at, duration_ms, metrics->>'network_route' network_route
        from console_connection_tests where console_id=%s order by run_at desc limit 20
    ''', (c['id'],)))
    out['last_health'] = jsonable(one(conn, 'select * from console_health_samples where console_id=%s order by checked_at desc limit 1', (c['id'],)))
    out['current_assignments'] = jsonable(all_(conn, '''select a.id, g.title, a.starts_at, a.ends_at from console_game_assignments a join games g on g.id=a.game_id
                                                      where a.console_id=%s and a.status='active' and a.starts_at <= %s and a.ends_at > %s order by g.title, a.id''',
                                             (c['id'], timeutil.now(), timeutil.now())))
    out['current_assignment'] = next(iter(out['current_assignments']), None)  # compatibilidade
    out['pairing'] = jsonable(one(conn, '''select p.id,
        case when public.profile_requirement_enforced(d.id,clock_timestamp()) and p.profile_version<>d.profile_version then 'revoked' else p.status end status,
        p.paired_at,p.pairing_code_expires_at from remote_play_pairings p
        join consoles c on c.id=p.console_id join physical_console_devices d on d.id=c.physical_device_id
        where p.console_id=%s order by p.created_at desc limit 1''', (c['id'],)))
    out['active_session'] = jsonable(one(conn, "select id, status, contract_ends_at from game_sessions where console_id=%s and status in ('ready','active')", (c['id'],)))
    from ..services import spectator_consoles
    out['spectator_warning'] = spectator_consoles.warning(out, get_settings(conn))
    out['cloud_binding'] = jsonable(ps5_cloud.cloud_binding_summary(conn, c['id']))
    return out


@router.get('/console-now')
def console_now_view(p: Principal = Depends(OPERATOR)):
    """Card 569: tela "Agora", só leitura. Sessão e cliente seguem o menu Sessões e incidentes."""
    from ..services import console_now
    with tx() as conn:
        return jsonable(console_now.snapshot(conn, show_sessions=is_allowed(p.permissions, menu_key('sessoes'))))


@router.get('/consoles')
def list_consoles(p: Principal = Depends(OPERATOR)):
    with tx() as conn:
        return [_console_view(conn, c) for c in all_(conn, 'select * from consoles where deleted_at is null order by code')]


@router.post('/consoles', status_code=201)
def create_console(body: ConsoleIn, p: Principal = Depends(ADMIN)):
    return register_console(body, p.user_id)


def _console_name(value) -> str:
    name = value.strip() if isinstance(value, str) else ''
    if not 2 <= len(name) <= 60:
        raise unprocessable('validation_error', 'Informe um nome para o console, de 2 a 60 caracteres.')
    return name


def register_console(body: ConsoleIn, actor_id: str, owner_user_id: str | None = None):
    name = _console_name(body.name)
    code = body.code.strip().upper()
    if not re.match(r'^[A-Z0-9-]{3,30}$', code):
        raise unprocessable('validation_error', 'Código inválido (ex.: PS5-01).')
    with tx() as conn:
        plat = one(conn, 'select * from platforms where code=%s', (body.platform_code,))
        if not plat:
            raise unprocessable('invalid_platform', 'Plataforma inválida.')
        if one(conn, 'select 1 from consoles where code=%s and deleted_at is null', (code,)):
            raise conflict('code_taken', 'Já existe console com este código.')
        data = body.model_dump(exclude={'platform_code'})
        data.update(code=code, name=name)
        try:
            c = insert(conn, 'consoles', {**data, 'platform_id': plat['id'], 'manufacturer': body.manufacturer or plat['manufacturer'],
                                          'created_by': actor_id, 'updated_by': actor_id, 'owner_user_id': owner_user_id})
        except psycopg.errors.UniqueViolation:
            raise conflict('code_taken', 'Já existe um console com o código ou identificador informado.')
        insert(conn, 'console_connection_configs', {'console_id': c['id'], 'method': 'unconfigured', 'bitrate_kbps': 6000})
        from ..services import spectator_consoles
        spectator_consoles.prune_deleted(conn)
        return _console_view(conn, c)


@router.get('/consoles/{cid}')
def get_console(cid: uuid.UUID, p: Principal = Depends(OPERATOR)):
    with tx() as conn:
        c = one(conn, 'select * from consoles where id=%s and deleted_at is null', (cid,))
        if not c:
            raise not_found()
        out = _console_view(conn, c)
        out['method_history'] = jsonable(all_(conn, 'select id, from_method, to_method, reason, changed_by, created_at from console_method_changes where console_id=%s order by created_at desc', (cid,)))
        out['hours'] = jsonable(all_(conn, 'select weekday, opens_at, closes_at from console_operating_hours where console_id=%s order by weekday, opens_at', (cid,)))
        return out


@router.get('/consoles/{cid}/video-quality')
def get_console_video_quality(cid: uuid.UUID, agent_id: uuid.UUID | None = None, p: Principal = Depends(OPERATOR)):
    from ..services import video_quality
    return video_quality.get_console_video_quality(str(cid), agent_id_override=str(agent_id) if agent_id else None)


class ConsoleDiscoveryIn(BaseModel):
    agent_id: uuid.UUID


@router.post('/consoles/{cid}/discover-lan')
def discover_console_lan(cid: uuid.UUID, body: ConsoleDiscoveryIn, p: Principal = Depends(ADMIN)):
    security.rate_limit(f'console-lan-discovery:{p.user_id}', 12, 60)
    with tx() as conn:
        console = one(conn, '''
            select p.code from consoles c join platforms p on p.id=c.platform_id
            where c.id=%s and c.deleted_at is null
        ''', (cid,))
        if not console:
            raise not_found('Console não encontrado.')
        if console['code'] not in ('PS4', 'PS5'):
            raise unprocessable('unsupported_console', 'A pesquisa local de Remote Play está disponível para PS4 e PS5.')
        agent = one(conn, '''
            select endpoint_url, outbound_token_enc from console_agents
            where id=%s and not is_simulated
        ''', (body.agent_id,))
        if not agent or not agent['endpoint_url'] or not agent['outbound_token_enc']:
            raise unprocessable('agent_not_ready', 'Selecione um agente real com endereço e credenciais configurados.')
        ref = ConsoleRef(str(cid), console['code'], 'remote_play_direct', agent_endpoint=agent['endpoint_url'],
                         agent_token=security.decrypt(agent['outbound_token_enc']))
    adapter = get_adapter(ref.method)
    try:
        result = adapter.discover_lan(ref)
    except AdapterError as error:
        raise AppError(502, 'discovery_unavailable', str(error))
    if not result.ok:
        raise AppError(502, 'discovery_failed', result.message)
    devices = {}
    for item in result.data.get('devices', []):
        try:
            address = str(ip_address(item['address']))
        except (KeyError, ValueError, TypeError):
            continue
        devices[address] = {'address': address, 'name': str(item.get('name') or '')[:120]}
    return list(devices.values())


OWNER_CONSOLE_MESSAGE = 'O cadastro deste console é do proprietário. A equipe só pode escolher o agente e colocar em manutenção.'


def _deny_owner_console(cid, conn=None) -> None:
    """Card 396: a equipe não altera console de proprietário por API (somente agente e manutenção).

    Imposto no backend em todas as rotas administrativas que mudam cadastro, conexão, horário ou testes; o proprietário
    usa as rotas /owner e o console da plataforma (sem dono) segue editável."""
    def check(db):
        row = one(db, 'select owner_user_id from consoles where id=%s and deleted_at is null', (cid,))
        if row and row['owner_user_id'] is not None:
            raise forbidden(OWNER_CONSOLE_MESSAGE)
    if conn is not None:
        return check(conn)
    with tx() as db:
        check(db)


@router.patch('/consoles/{cid}')
def patch_console(cid: uuid.UUID, body: dict, p: Principal = Depends(ADMIN)):
    if 'name' in body:
        body['name'] = _console_name(body['name'])
    with tx() as conn:
        if 'code' in body:
            body['code'] = str(body['code']).upper()
        platform_code = body.pop('platform_code', None)
        c = one(conn, 'select * from consoles where id=%s and deleted_at is null for update', (cid,))
        if not c:
            raise not_found()
        if c['owner_user_id'] is not None:
            # Card 396: o cadastro de console de proprietário é dele; a equipe só escolhe o agente
            # (/console-onboardings/{cid}/owner-agent) e coloca em manutenção (/consoles/{cid}/status).
            raise forbidden(OWNER_CONSOLE_MESSAGE)
        from ..services.psapp_flow import guard_console_change
        guard_console_change(conn, cid)
        fields = CONSOLE_FIELDS
        if platform_code is not None:
            platform = one(conn, 'select id, manufacturer from platforms where code=%s', (platform_code,))
            if not platform:
                raise unprocessable('invalid_platform', 'Selecione uma plataforma válida.')
            if platform['id'] != c['platform_id']:
                cfg = one(conn, 'select method from console_connection_configs where console_id=%s', (cid,))
                if c['is_published'] or (cfg and cfg['method'] != 'unconfigured'):
                    raise conflict('connection_in_use', 'Despublique o console e desative a conexão antes de mudar a plataforma.')
                if _future_paid(conn, console_id=cid) or one(conn, '''
                    select 1 from console_game_assignments a where a.console_id=%s and a.status='active'
                    and a.ends_at > %s and not exists (
                        select 1 from game_platforms gp where gp.game_id=a.game_id and gp.platform_id=%s
                    )
                ''', (cid, timeutil.now(), platform['id'])):
                    raise conflict('platform_in_use', 'Resolva reservas e remova vínculos de jogos incompatíveis antes de mudar a plataforma.')
                body.update(platform_id=platform['id'], manufacturer=platform['manufacturer'])
                fields = fields | {'platform_id'}
        c = _patch(conn, 'consoles', cid, {**body, 'updated_by': p.user_id}, fields)
        return _console_view(conn, c)


class StatusIn(BaseModel):
    status: str
    reason: str = Field(min_length=3, max_length=500)
    resolution: str | None = None


@router.get('/consoles/{cid}/maintenance-preview')
def maintenance_preview(cid: uuid.UUID, p: Principal = Depends(OPERATOR)):
    with tx() as conn:
        if not one(conn, 'select 1 from consoles where id=%s and deleted_at is null', (cid,)):
            raise not_found()
        rows = all_(conn, '''
            select r.code, r.starts_at, coalesce(sum(p.amount_cents), 0) refund_cents
            from reservations r left join payments p on p.reservation_id=r.id and p.status='approved'
            where r.console_id=%s and r.status in ('pending_payment','confirmed','active') and r.ends_at>%s
            group by r.id order by r.starts_at
        ''', (cid, timeutil.now()))
    return jsonable(_hide_money(p, rows, 'refund_cents'))


@router.post('/consoles/{cid}/status')
def set_console_status(cid: uuid.UUID, body: StatusIn, p: Principal = Depends(OPERATOR)):
    """Operador pode colocar em manutenção/desativar. Reservas afetadas exigem resolução explícita."""
    if body.status not in ('maintenance', 'online', 'disabled'):
        raise unprocessable('validation_error', 'Status inválido.')
    with tx() as conn:
        c = one(conn, 'select * from consoles where id=%s for update', (cid,))
        if not c:
            raise not_found()
        if c['owner_user_id'] is not None:
            # Card 396: console de proprietário só entra e sai de manutenção; nunca desativar nem "religar" por recálculo.
            if body.status == 'disabled':
                raise forbidden(OWNER_CONSOLE_MESSAGE)
            if body.status == 'online' and c['status'] != 'maintenance':
                raise conflict('not_in_maintenance', 'Só é possível encerrar a manutenção de um console que está em manutenção.')
        if body.status in ('maintenance', 'disabled'):
            _resolve_affected(conn, _future_paid(conn, console_id=cid), body.resolution, body.reason, p.user_id)
            conn.execute('update consoles set status=%s, is_published=false where id=%s', (body.status, cid))
            catalog_service.invalidate_after_commit(conn)
        else:
            cfg = one(conn, 'select validated_at from console_connection_configs where console_id=%s', (cid,))
            conn.execute('update consoles set status=%s where id=%s', ('online' if cfg and cfg['validated_at'] else 'unconfigured', cid))
            catalog_service.invalidate_after_commit(conn)
        audit_event(conn, 'console.status_changed', 'consoles', cid, reason=body.reason, details={'status': body.status})
        return _console_view(conn, one(conn, 'select * from consoles where id=%s', (cid,)))


def _release_agent_connection(ref) -> None:
    """Encerra a conexão que o agente mantém com o console (melhor esforço).

    Sem isso, excluir ou reconfigurar um console deixava a sessão Remote Play aberta no agente e o PS4
    recusava as próximas conexões ("Another Remote Play session is connected to host").
    """
    if ref is None or ref.method in ('unconfigured', 'simulated'):
        return
    try:
        get_adapter(ref.method).disconnect(ref)
    except Exception:  # agente fora do ar ou método sem agente: nada a liberar daqui
        pass


@router.delete('/consoles/{cid}')
def delete_console(cid: uuid.UUID, body: DeleteIn, p: Principal = Depends(ADMIN)):
    with tx() as conn:
        c = one(conn, 'select id, owner_user_id from consoles where id=%s and deleted_at is null for update', (cid,))
        if not c:
            raise not_found('Console não encontrado.')
        if owner_program.is_active_owner(conn, c['owner_user_id']):
            # Console de proprietário: só ele exclui (/owner/consoles/{id}). Órfão (dono excluído ou sem o papel) a equipe exclui.
            raise forbidden(OWNER_CONSOLE_MESSAGE)
        if one(conn, "select 1 from game_sessions where console_id=%s and status in ('ready','active')", (cid,)):
            raise conflict('active_session', 'Não é possível excluir: há uma sessão de jogo ativa neste console.')
        fut = _future_paid(conn, console_id=cid)
        if fut:
            raise conflict('has_reservations', f'Não é possível excluir: {len(fut)} reserva(s) futura(s) neste console. '
                           'Coloque em manutenção com reembolso (ou remarque as reservas) antes de excluir.',
                           reservations=[{'code': r['code'], 'starts_at': r['starts_at'].isoformat()} for r in fut])
        if one(conn, '''
            select 1 from reservations where console_id=%s
            and status='pending_payment' and hold_expires_at>%s
        ''', (cid, timeutil.now())):
            raise conflict('has_reservations', 'Aguarde as reservas provisórias terminarem antes de excluir.')
        audit_event(conn, 'console.deleted', 'consoles', cid, reason=body.reason)
        previous = console_ref(conn, cid)
        retire_console(conn, cid)
    _release_agent_connection(previous)
    return {'ok': True}


class ReleaseConsoleIn(BaseModel):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=500)]


@router.post('/consoles/{cid}/multiplayer-gate/enroll')
def enroll_multiplayer_gate(cid: uuid.UUID, body: ReleaseConsoleIn, p: Principal = Depends(SUPER)):
    from ..services import mel0049_gate
    with tx(p.user_id) as conn:
        ref = console_ref(conn, cid)
        if (ref.platform_code != 'PS5' or ref.method != 'remote_play_native'
                or ref.settings.get('network_route') != 'internet_psn'
                or ref.settings.get('central_exclusion_enabled') is not True):
            raise conflict('gate_enrollment_unavailable', 'A trava exige PS5 PSN com concessão operacional.')
        mel0049_gate.enroll_locked(conn, cid, body.reason)
        catalog_service.invalidate_after_commit(conn)
    return {'ok': True, 'message': 'Trava cadastrada em estado bloqueado.'}


@router.post('/consoles/{cid}/multiplayer-gate/release')
def release_multiplayer_gate(cid: uuid.UUID, body: ReleaseConsoleIn, p: Principal = Depends(SUPER)):
    from ..services import mel0049_gate
    with tx(p.user_id) as conn:
        mel0049_gate.manual_release_locked(conn, cid, body.reason)
        catalog_service.invalidate_after_commit(conn)
    return {'ok': True}


@router.post('/consoles/{cid}/multiplayer-gate/recover')
def recover_multiplayer_gate(cid: uuid.UUID, body: ReleaseConsoleIn, p: Principal = Depends(SUPER)):
    """Solicita abertura explícita; somente o aceite do agente muda a trava."""
    with tx(p.user_id) as conn:
        if not one(conn, 'select id from consoles where id=%s and deleted_at is null', (cid,)):
            raise not_found('Console não encontrado.')
        if one(conn, """select 1 from game_sessions where console_id in
                        (select public.physical_console_ids(%s)) and status in ('ready','active') limit 1""", (cid,)):
            raise conflict('active_session', 'Há sessão ativa no aparelho físico.')
        ref = console_ref(conn, cid)
        if (ref.platform_code != 'PS5' or ref.method != 'remote_play_native'
                or ref.settings.get('network_route') != 'internet_psn'
                or ref.settings.get('central_exclusion_enabled') is not True):
            raise conflict('gate_recovery_unavailable', 'A recuperação exige PS5 PSN com concessão operacional.')
        audit_event(conn, 'console.multiplayer_gate_recovery_requested', 'consoles', cid, reason=body.reason)
    try:
        result = get_adapter(ref.method).connect(ref)
    except AdapterError as error:
        with tx(p.user_id) as conn:
            audit_event(conn, 'console.multiplayer_gate_recovery_result', 'consoles', cid,
                        reason=body.reason, details={'result': 'dispatch_failed', 'code': error.code})
        raise AppError(409, error.code or 'gate_recovery_failed', 'Recuperação não iniciada; trava preservada.') from None
    running = isinstance(result.data, dict) and result.data.get('running') is True
    with tx(p.user_id) as conn:
        audit_event(conn, 'console.multiplayer_gate_recovery_result', 'consoles', cid,
                    reason=body.reason, details={'result': 'started' if result.ok or running else 'rejected'})
    if not result.ok and not running:
        raise conflict('gate_recovery_failed', 'Recuperação não iniciada; trava preservada.')
    return {'ok': True, 'message': 'Recuperação iniciada; aguarde a abertura aceita.'}


@router.get('/consoles/{cid}/cloud-suspension')
def cloud_suspension_status(cid: uuid.UUID, p: Principal = Depends(SUPER)):
    from ..services import cloud_suspension
    return cloud_suspension.status(cid)


@router.post('/consoles/{cid}/cloud-suspension/release')
def release_cloud_suspension(cid: uuid.UUID, body: ReleaseConsoleIn, p: Principal = Depends(SUPER)):
    from ..services import cloud_suspension
    return cloud_suspension.release(cid, body.reason, p)


@router.post('/consoles/{cid}/release')
def release_console(cid: uuid.UUID, body: ReleaseConsoleIn, p: Principal = Depends(SUPER)):
    with tx(p.user_id) as conn:
        if not one(conn, 'select id from consoles where id=%s and deleted_at is null', (cid,)):
            raise not_found('Console não encontrado.')
        if one(conn, "select 1 from game_sessions where console_id=%s and status in ('ready','active')", (cid,)):
            raise conflict('active_session', 'Não é possível liberar: há uma sessão de jogo em andamento neste console.')
        ref = console_ref(conn, cid)
    try:
        result = get_adapter(ref.method).disconnect(ref)
    except AdapterError as error:
        with tx(p.user_id) as conn:
            audit_event(conn, 'console.released', 'consoles', cid, reason=body.reason,
                        details={'actor_user_id': p.user_id, 'result': 'failed',
                                 'error_code': error.code, 'message': error.message})
        raise AppError(502, error.code or 'agent_unavailable', error.message or 'Agente indisponível para liberar o console.')
    if not getattr(result, 'ok', False):
        msg = getattr(result, 'message', '') or 'O agente não confirmou a liberação do console.'
        with tx(p.user_id) as conn:
            audit_event(conn, 'console.released', 'consoles', cid, reason=body.reason,
                        details={'actor_user_id': p.user_id, 'result': 'failed', 'message': msg})
        raise AppError(502, 'release_failed', msg)
    with tx(p.user_id) as conn:
        audit_event(conn, 'console.released', 'consoles', cid, reason=body.reason,
                    details={'actor_user_id': p.user_id, 'result': 'ok',
                             'message': result.message, 'simulated': bool(result.simulated)})
    return {'ok': True, 'message': result.message or 'Console liberado.', 'simulated': bool(result.simulated)}


class Ps5DiscoveryIn(BaseModel):
    account_id: uuid.UUID
    agent_id: uuid.UUID | None = None


@router.post('/consoles/{cid}/ps5-options')
def discover_ps5_options(cid: uuid.UUID, body: Ps5DiscoveryIn, p: Principal = Depends(ADMIN)):
    _deny_owner_console(cid)
    from ..core.deps import authorize_staff
    from ..services.ps5_discovery import discover
    # Preservar também a permissão de escrita já usada pelo cadastro.
    authorize_staff(p, 'admin', 'PUT', '/admin/consoles/{cid}/connection')
    return discover(cid, body.account_id, **({'agent_id': body.agent_id} if body.agent_id else {}))


class Ps5CloudBindingIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    account_id: uuid.UUID
    option_id: str = Field(min_length=20, max_length=8192)
    confirmed: StrictBool
    agent_id: uuid.UUID | None = None


@router.post('/consoles/{cid}/ps5-cloud-options')
def discover_ps5_cloud_options(cid: uuid.UUID, body: Ps5DiscoveryIn, p: Principal = Depends(ADMIN)):
    _deny_owner_console(cid)
    from ..core.deps import authorize_staff
    from ..services.ps5_cloud_discovery import discover_cloud_options
    authorize_staff(p, 'admin', 'PUT', '/admin/consoles/{cid}/connection')
    return discover_cloud_options(cid, body.account_id, **({'agent_id': body.agent_id} if body.agent_id else {}))


@router.put('/consoles/{cid}/ps5-cloud-binding')
def set_ps5_cloud_binding(cid: uuid.UUID, body: Ps5CloudBindingIn, p: Principal = Depends(ADMIN)):
    _deny_owner_console(cid)
    from ..core.deps import authorize_staff
    authorize_staff(p, 'admin', 'PUT', '/admin/consoles/{cid}/connection')
    return jsonable(ps5_cloud.save_cloud_binding(
        cid, body.account_id, body.option_id, body.confirmed, p, agent_id=body.agent_id,
    ))


@router.delete('/consoles/{cid}/ps5-cloud-binding')
def delete_ps5_cloud_binding(cid: uuid.UUID, body: DeleteIn, p: Principal = Depends(ADMIN)):
    _deny_owner_console(cid)
    from ..core.deps import authorize_staff
    authorize_staff(p, 'admin', 'PUT', '/admin/consoles/{cid}/connection')
    return jsonable(ps5_cloud.remove_cloud_binding(cid, body.reason, p))


@router.put('/consoles/{cid}/connection')
def set_connection(cid: uuid.UUID, body: ConnectionIn, p: Principal = Depends(ADMIN)):
    _deny_owner_console(cid)
    connection_config.apply_connection(cid, body, p)
    with tx() as conn:
        return _console_view(conn, one(conn, 'select * from consoles where id=%s', (cid,)))


@router.post('/consoles/{cid}/connection/rollback/{change_id}')
def rollback_connection(cid: uuid.UUID, change_id: uuid.UUID, p: Principal = Depends(ADMIN)):
    _deny_owner_console(cid)
    with tx() as conn:
        ch = one(conn, 'select * from console_method_changes where id=%s and console_id=%s', (change_id, cid))
        if not ch:
            raise not_found()
    snap = ch['config_snapshot']
    body = ConnectionIn(**{k: snap.get(k) for k in ConnectionIn.model_fields if k in snap and snap.get(k) is not None},
                        reason=f'Rollback da alteração {change_id}')
    return set_connection(cid, body, p)


TEST_TYPES = ('discover', 'pair', 'psn_auth', 'connection', 'video_audio', 'controls', 'heartbeat', 'latency')
CONNECT_WAIT = 60.0      # segundos que o teste manual de conexão espera o agente concluir
PSN_DIAGNOSTIC_WAIT = 480.0  # cobre as tentativas de conexão e a espera pela primeira imagem


class PairIn(BaseModel):
    code: str | None = Field(default=None, max_length=12)


def _manual_diagnostic(cid, principal, execute):
    from ..services import operational_leases
    if not operational_leases.recover_diagnostics(cid):
        raise conflict('operation_cleanup_pending', 'Aguarde a limpeza confirmada do diagnóstico anterior.')
    with tx() as conn:
        if not one(conn, 'select id from consoles where id=%s and deleted_at is null for update', (cid,)):
            raise not_found()
        busy = one(conn, """select 1 from game_sessions where console_id=%s and agent_cleanup_pending
                            union all select 1 from console_preparations where console_id=%s
                            and attempt_until > clock_timestamp()
                            union all select 1 from console_diagnostic_runs where console_id=%s
                            and status in ('queued','running','cancelling') limit 1""", (cid, cid, cid))
        if busy:
            raise conflict('console_operation_pending', 'Aguarde o encerramento ou a preparação do console antes de testar.')
        agent_capacity.require_diagnostic_slot(conn, cid)
        try:
            with conn.transaction():
                run = insert(conn, 'console_diagnostic_runs', {
                    'console_id': cid, 'requested_by': principal.user_id, 'status': 'running',
                    'started_at': timeutil.now(), 'created_at': timeutil.now(),
                })
        except psycopg.errors.UniqueViolation:
            raise conflict('diagnostic_in_progress', 'Já existe um diagnóstico para este console.')
    status = 'failed'
    try:
        result = execute(run['id'])
        status = 'completed'
        return result
    finally:
        with tx() as conn:
            conn.execute("""update console_diagnostic_runs set status=case when status='cancelling' then 'cancelled' else %s end,
                            finished_at=%s, pairing_code_enc=null where id=%s and status in ('running','cancelling')""",
                         (status, timeutil.now(), run['id']))
        operational_leases.cleanup_diagnostic(run['id'])


@router.post('/consoles/{cid}/diagnostics/run-all')
def run_all_tests(cid: uuid.UUID, body: PairIn | None = None, p: Principal = Depends(ADMIN)):
    _deny_owner_console(cid)
    return {'results': run_diagnostic_batch(cid, body, p)}


def run_diagnostic_batch(cid: uuid.UUID, body: PairIn | None, p: Principal, on_result=None,
                         *, test_type: str | None = None, run_id: uuid.UUID | None = None):
    if not is_allowed(p.permissions, action_key('POST', '/admin/consoles/{cid}/tests/{test_type}')):
        raise forbidden()
    if run_id is None:
        return _manual_diagnostic(cid, p, lambda claimed: run_diagnostic_batch(
            cid, body, p, on_result, test_type=test_type, run_id=claimed))
    from ..services import operational_leases
    if not operational_leases.recover_diagnostics(cid):
        raise conflict('operation_cleanup_pending', 'Aguarde a limpeza confirmada do diagnóstico anterior.')
    with tx() as conn:
        config = one(conn, '''
            select cfg.method, cfg.network_route from consoles c
            join console_connection_configs cfg on cfg.console_id=c.id
            where c.id=%s and c.deleted_at is null
        ''', (cid,))
        if not config:
            raise not_found()
        if config['method'] == 'unconfigured':
            raise conflict('not_configured', 'Configure o método de conexão antes de testar.')
    results = []
    connection_passed = False
    for test in (test_type,) if test_type else TEST_TYPES:
        _require_running_diagnostic(run_id)
        if test == 'psn_auth' and config['network_route'] != 'internet_psn':
            continue
        if not test_type and test == 'discover' and config['network_route'] == 'internet_psn':
            result = {'test_type': test, 'result': 'not_available',
                      'message': 'A localização do console pela PSN faz parte do teste de conexão.'}
        elif not test_type and test == 'pair' and config['method'] != 'simulated' and (
            not body or not body.code or config['network_route'] == 'internet_psn'
        ):
            result = {'test_type': test, 'result': 'not_available',
                      'message': 'Pareamento manual exige um código e uma rota compatível.'}
        elif test == 'psn_auth' and not is_allowed(p.permissions, 'menu:contas-psn',
                                                  action_key('POST', '/admin/psn-accounts/{account_id}/test')):
            result = {'test_type': test, 'result': 'not_available', 'message': 'Ação sem permissão.'}
        elif not test_type and test in ('video_audio', 'controls') and not connection_passed:
            result = {'test_type': test, 'result': 'not_available',
                      'blocked_by': 'connection', 'message': 'O teste depende de uma conexão bem-sucedida com o console.'}
        else:
            result = _run_test(cid, test, body, p, run_id=run_id)
        if test == 'connection':
            connection_passed = result['result'] == 'passed'
        results.append(result)
        if on_result is not None:
            on_result(result)
    return results


class DiagnosticIn(PairIn):
    test_type: str | None = None


def require_no_active_session(conn, cid: uuid.UUID, message: str = 'Há uma sessão em andamento neste console.') -> None:
    if one(conn, "select 1 from game_sessions where console_id in (select public.physical_console_ids(%s)) and status in ('ready','active')", (cid,)):
        raise conflict('active_session', message)


@router.post('/consoles/{cid}/diagnostic-runs', status_code=202)
def enqueue_diagnostic_run(cid: uuid.UUID, body: DiagnosticIn | None = None, p: Principal = Depends(ADMIN)):
    _deny_owner_console(cid)
    if not is_allowed(p.permissions, action_key('POST', '/admin/consoles/{cid}/tests/{test_type}')):
        raise forbidden()
    if body and body.test_type and body.test_type not in TEST_TYPES:
        raise unprocessable('unknown_test', 'Teste desconhecido.')
    with tx(p.user_id) as conn:
        configuration = one(conn, '''
            select cc.method from console_connection_configs cc join consoles c on c.id=cc.console_id
            where c.id=%s and c.deleted_at is null for update of c
        ''', (cid,))
        if not configuration:
            raise not_found()
        if configuration['method'] == 'unconfigured':
            raise conflict('not_configured', 'Configure o método de conexão antes de testar.')
        require_no_active_session(conn, cid)
        active = one(conn, '''
            select id, status from console_diagnostic_runs
            where console_id=%s and status in ('queued','running','cancelling')
        ''', (cid,))
        if active:
            return jsonable(active)
        row = insert(conn, 'console_diagnostic_runs', {
            'console_id': cid, 'requested_by': p.user_id,
            'created_at': timeutil.now(),
            'test_type': body.test_type if body else None,
            'pairing_code_enc': security.encrypt(body.code) if body and body.code else None,
        }, returning='id, status')
        audit_event(conn, 'console.diagnostics_queued', 'console_diagnostic_runs', row['id'])
    from ..diagnostic_worker import wake_diagnostics  # import tardio: o worker importa este módulo
    wake_diagnostics()
    return jsonable(row)


@router.get('/consoles/{cid}/diagnostic-runs/{run_id}')
def diagnostic_run(cid: uuid.UUID, run_id: uuid.UUID, p: Principal = Depends(ADMIN)):
    with tx() as conn:
        row = one(conn, '''
            select id, status, test_type, results, error, created_at, started_at, finished_at
            from console_diagnostic_runs where id=%s and console_id=%s
        ''', (run_id, cid))
    if not row:
        raise not_found()
    return jsonable(row)


@router.post('/consoles/{cid}/diagnostic-runs/{run_id}/cancel')
def cancel_diagnostic_run(cid: uuid.UUID, run_id: uuid.UUID, p: Principal = Depends(ADMIN)):
    with tx(p.user_id) as conn:
        return cancel_console_diagnostic(conn, cid, run_id)


def cancel_console_diagnostic(conn, cid, run_id):
    row = one(conn, '''
        select id, status from console_diagnostic_runs where id=%s and console_id=%s for update
    ''', (run_id, cid))
    if not row:
        raise not_found()
    if row['status'] in ('queued', 'running'):
        queued = row['status'] == 'queued'
        row = one(conn, '''
            update console_diagnostic_runs set status=%s, pairing_code_enc=null, finished_at=%s
            where id=%s returning id, status
        ''', ('cancelled' if queued else 'cancelling', timeutil.now() if queued else None, run_id))
        audit_event(conn, 'console.diagnostics_cancelled', 'console_diagnostic_runs', run_id)
    return jsonable(row)


@router.delete('/consoles/{cid}/tests')
def clear_tests(cid: uuid.UUID, body: DeleteIn, p: Principal = Depends(ADMIN)):
    """Limpa o HISTÓRICO de testes exibido no painel. As validações (vídeo/áudio/controle/heartbeat) não mudam.
    Cada linha apagada fica registrada na auditoria (trigger), além do evento abaixo."""
    _deny_owner_console(cid)
    with tx() as conn:
        if not one(conn, 'select 1 from consoles where id=%s and deleted_at is null for update', (cid,)):
            raise not_found()
        if one(conn, "select 1 from console_diagnostic_runs where console_id=%s and status in ('queued','running','cancelling')", (cid,)):
            raise conflict('diagnostic_in_progress', 'Cancele ou aguarde o diagnóstico antes de limpar o histórico.')
        n = conn.execute('delete from console_connection_tests where console_id=%s', (cid,)).rowcount
        runs = conn.execute('delete from console_diagnostic_runs where console_id=%s', (cid,)).rowcount
        audit_event(conn, 'console.tests_cleared', 'consoles', cid, reason=body.reason, details={'removed': n, 'runs_removed': runs})
    return {'ok': True, 'removed': n}


@router.post('/consoles/{cid}/tests/{test_type}')
def run_test(cid: uuid.UUID, test_type: str, body: PairIn | None = None, p: Principal = Depends(ADMIN)):
    _deny_owner_console(cid)
    return _run_test(cid, test_type, body, p)


def _require_running_diagnostic(run_id: uuid.UUID | None, conn=None):
    if run_id is None:
        return
    if conn is None:
        with tx() as db:
            _require_running_diagnostic(run_id, db)
        return
    row = one(conn, 'select status from console_diagnostic_runs where id=%s for update', (run_id,))
    if not row or row['status'] != 'running':
        raise conflict('diagnostic_cancelled', 'Diagnóstico cancelado.')


def _run_test(cid: uuid.UUID, test_type: str, body: PairIn | None, p: Principal,
              *, run_id: uuid.UUID | None = None):
    """Executa teste REAL via adaptador. O simulador responde como simulado; métodos não implementados falham."""
    if test_type not in TEST_TYPES:
        raise not_found()
    if test_type == 'psn_auth' and not is_allowed(p.permissions, 'menu:contas-psn',
                                                  action_key('POST', '/admin/psn-accounts/{account_id}/test')):
        raise forbidden()
    if run_id is None:
        return _manual_diagnostic(cid, p, lambda claimed: _run_test(cid, test_type, body, p, run_id=claimed))
    with tx() as conn:
        c = one(conn, 'select * from consoles where id=%s and deleted_at is null', (cid,))
        if not c:
            raise not_found()
        cfg_at_start = one(conn, 'select version, psn_account_id, network_route from console_connection_configs where console_id=%s for share', (cid,))
        if not cfg_at_start:
            raise conflict('not_configured', 'Configure o método de conexão antes de testar.')
        ref = console_ref(conn, cid)
    if ref.method == 'unconfigured':
        raise conflict('not_configured', 'Configure o método de conexão antes de testar.')
    adapter = get_adapter(ref.method)
    started = time_mod.monotonic()
    result, message, data, metrics = 'failed', '', {}, {}
    reported_simulated = in_progress = False
    try:
        if test_type == 'discover':
            # Explicit diagnostics own their operation; status polling never does.
            # _manual_diagnostic/worker always clean the run's grant on completion.
            from ..services import operational_leases
            _require_running_diagnostic(run_id)
            try:
                grant = operational_leases.acquire(ref)
            except AppError as exc:
                raise AdapterError(exc.code, exc.message) from None
            if grant:
                ref.settings['central_exclusion_generation'] = grant['generation']
            r = adapter.discover_console(ref)
        elif test_type == 'pair':
            r = adapter.pair_console(ref, body.code if body else None)
        elif test_type == 'psn_auth':
            if cfg_at_start['network_route'] != 'internet_psn' or not cfg_at_start['psn_account_id']:
                raise AdapterError('not_implemented', 'O teste de autenticação exige uma conta configurada na rota Internet via PSN.')
            checked = psn_accounts.test_account_login(cfg_at_start['psn_account_id'])
            r = type('AuthResult', (), {'ok': checked['ok'],
                                      'message': 'O agente autenticou a conta pela PSN.' if checked['ok']
                                      else 'O agente não conseguiu autenticar a conta pela PSN.'})()
        elif test_type == 'connection':
            # Pela PSN, a tarefa em segundo plano aguarda as tentativas do agente.
            psn_diagnostic = run_id is not None and cfg_at_start['network_route'] == 'internet_psn'
            deadline = time_mod.monotonic() + (PSN_DIAGNOSTIC_WAIT if psn_diagnostic else CONNECT_WAIT)
            r = adapter.connect(ref)
            while not r.ok and (getattr(r, 'data', {}) or {}).get('running') and time_mod.monotonic() < deadline:
                time_mod.sleep(2)
                _require_running_diagnostic(run_id)
                r = adapter.poll_connection(ref) if psn_diagnostic else adapter.connect(ref)
            if psn_diagnostic and not r.ok and (r.data or {}).get('running'):
                raise AdapterError('connection_timeout', f'A conexão pela PSN não terminou dentro do prazo. Último estado: {r.message}')
        elif test_type == 'video_audio':
            r = adapter.test_video_audio(ref)
        elif test_type == 'controls':
            r = adapter.test_controls(ref)
        elif test_type == 'latency':
            m = adapter.get_metrics(ref)
            metrics = m.to_dict()
            r = type('R', (), {'ok': m.rtt_ms is not None, 'message': 'Latência medida.' if m.rtt_ms is not None else
                               'Latência não disponível fora de uma sessão: é medida pelo navegador do jogador durante a partida.',
                               'data': {'no_measurement': m.rtt_ms is None}})()
        else:
            r = adapter.health_check(ref)
        result, message, data = ('passed' if r.ok else 'failed'), r.message, getattr(r, 'data', {}) or {}
        if test_type == 'controls':
            metrics = data.copy()
            if data.get('control_result') == 'inconclusive':
                result = 'inconclusive'
        if test_type == 'latency' and data.get('no_measurement'):
            result = 'not_available'        # ausência de medição não é falha do console
        reported_simulated = bool(getattr(r, 'simulated', False))
        if not r.ok and data.get('running'):
            # Conexão real em andamento no agente (acordar + conectar leva até 1 min): ainda não é falha.
            in_progress, result = True, 'not_available'
            message = f'{message} Clique em "Testar" de novo em alguns segundos para ver o resultado.'
    except AdapterError as e:
        result = 'not_available' if e.code in ('not_implemented', 'operation_lease_required') else 'failed'
        message = e.message
    except AppError as e:
        if test_type != 'psn_auth':
            raise
        message = f'Falha na autenticação PSN ({e.code}).'
    # Um agente real que responda "simulado" não pode validar canais de um console real.
    simulated = adapter.simulated or reported_simulated
    if reported_simulated and not adapter.simulated and result == 'passed':
        result = 'not_available'
        message = (message + ' ' if message else '') + '(resposta SIMULADA do agente — não valida o console real)'
    n = timeutil.now()
    duration_ms = round((time_mod.monotonic() - started) * 1000)
    with tx() as conn:
        _require_running_diagnostic(run_id, conn)
        if not one(conn, 'select id from consoles where id=%s and deleted_at is null for update', (cid,)):
            raise not_found()
        cfg = one(conn, 'select * from console_connection_configs where console_id=%s for update', (cid,))
        if not cfg or cfg['version'] != cfg_at_start['version']:
            raise conflict('configuration_changed', 'A conexão foi alterada durante o teste. Execute o teste novamente.')
        # O painel repete o teste enquanto a conexão está em andamento: a linha "em andamento" anterior é substituída
        # (o histórico mostra o andamento atual ou o resultado final, não uma pilha de "em andamento").
        conn.execute("delete from console_connection_tests where id = (select id from console_connection_tests "
                     "where console_id=%s and test_type=%s order by created_at desc limit 1) "
                     "and result='not_available' and message like 'Em andamento%%'", (cid, test_type))
        # O histórico SQL mantém o contrato existente; o motivo específico fica em metrics.
        stored_result = 'not_available' if result == 'inconclusive' else result
        insert(conn, 'console_connection_tests', {'console_id': cid, 'test_type': test_type, 'result': stored_result,
                                                  'simulated': simulated, 'message': message,
                                                  'metrics': Jsonb({**metrics, 'network_route': cfg_at_start['network_route']}), 'run_by': p.user_id,
                                                  'duration_ms': duration_ms})
        col = {'video_audio': ['video_validated_at', 'audio_validated_at'], 'controls': ['control_validated_at'],
               'heartbeat': ['heartbeat_validated_at'], 'connection': []}.get(test_type)
        if col is not None and not in_progress:
            if result == 'passed':
                for k in col:
                    conn.execute(f'update console_connection_configs set {k}=%s where id=%s', (n, cfg['id']))
                if test_type == 'connection':
                    conn.execute("update console_connection_configs set connection_status='online', last_check_at=%s where id=%s", (n, cfg['id']))
            else:
                for k in col:
                    conn.execute(f'update console_connection_configs set {k}=null, validated_at=null where id=%s', (cfg['id'],))
                if result != 'inconclusive':
                    conn.execute("update console_connection_configs set connection_status='error', last_check_at=%s where id=%s", (n, cfg['id']))
                conn.execute('update consoles set is_published=false where id=%s', (cid,))
                catalog_service.invalidate_after_commit(conn)
        if test_type == 'pair' and result == 'passed' and data.get('secret_reference'):
            conn.execute("update remote_play_pairings set status='revoked', revoked_at=%s where console_id=%s and status in ('pending','paired')", (n, cid))
            insert(conn, 'remote_play_pairings', {'console_id': cid, 'agent_id': cfg['agent_id'], 'status': 'paired',
                                                  'secret_reference': data['secret_reference'], 'paired_at': n, 'initiated_by': p.user_id})
        cfg = one(conn, 'select * from console_connection_configs where console_id=%s', (cid,))
        if all(cfg[k] for k in ('video_validated_at', 'audio_validated_at', 'control_validated_at', 'heartbeat_validated_at')) \
                and cfg['connection_status'] == 'online' and not cfg['validated_at']:
            conn.execute('update console_connection_configs set validated_at=%s, validated_by=%s where id=%s', (n, p.user_id, cfg['id']))
            catalog_service.invalidate_after_commit(conn)
            conn.execute("update consoles set status='online' where id=%s and status in ('offline','unconfigured','degraded')", (cid,))
    return {'test_type': test_type, 'result': result, 'message': message, 'simulated': simulated,
            'duration_ms': duration_ms,
            'metrics': metrics or None, 'network_route': cfg_at_start['network_route'], 'in_progress': in_progress}


@router.post('/consoles/{cid}/publish')
def publish_console(cid: uuid.UUID, p: Principal = Depends(ADMIN)):
    _deny_owner_console(cid)   # só o proprietário coloca o console dele à venda (/owner/consoles/{id}/publish)
    return _publish_console(cid)


@router.post('/console-onboardings/{cid}/publish')
def publish_onboarding(cid: uuid.UUID, p: Principal = Depends(SUPER)):
    if not is_allowed(p.permissions, 'level:admin', 'menu:consoles',
                      action_key('POST', '/admin/consoles/{cid}/publish')):
        raise forbidden()
    _deny_owner_console(cid)
    return _publish_console(cid, require_assignment=True)


class OwnerAgentIn(BaseModel):
    agent_id: uuid.UUID


@router.put('/console-onboardings/{cid}/owner-agent')
def set_owner_agent(cid: uuid.UUID, body: OwnerAgentIn, p: Principal = Depends(SUPER)):
    with tx(p.user_id) as conn:
        console = one(conn, '''
            select owner_user_id, is_published from consoles where id=%s and deleted_at is null for update
        ''', (cid,))
        if not console or console['owner_user_id'] is None:
            raise not_found()
        if console['is_published']:
            raise conflict('console_published', 'Despublique o console antes de trocar o agente do proprietário.')
        psn_accounts._agent(conn, body.agent_id)
        agent_capacity.validate(conn, body.agent_id, candidate=cid)
        accounts = psapp_cleanup.linked_accounts(conn, cid)
        conn.execute('''
            update consoles set owner_onboarding_agent_id=%s,
              owner_requested_psn_account_id=case when owner_onboarding_agent_id=%s then owner_requested_psn_account_id end
            where id=%s
        ''', (body.agent_id, body.agent_id, cid))
        psapp_cleanup.release_unused(conn, accounts)
        audit_event(conn, 'owner.agent_assigned', 'consoles', cid, details={'agent_id': str(body.agent_id)})
    return {'ok': True}


def _publish_console(cid: uuid.UUID, require_assignment: bool = False, *, conn=None, owner_view: bool = False, stripe_token=None):
    # O proprietário já validou os requisitos na transação que mantém a trava.
    from app.services import stripe_readiness
    if conn is None:
        with tx() as read_conn:
            row = one(read_conn, 'select owner_user_id from consoles where id=%s and deleted_at is null', (cid,))
        stripe_token = stripe_readiness.prepare(row['owner_user_id']) if row else None
    try:
        if conn is not None:
            return _publish_console_in_transaction(conn, cid, require_assignment, owner_view, stripe_token)
        with tx() as conn:
            return _publish_console_in_transaction(conn, cid, require_assignment, owner_view, stripe_token)
    except psycopg.errors.CheckViolation:
        raise conflict('not_validated', 'Publicação bloqueada: valide vídeo, áudio, controle, heartbeat e conexão primeiro.')


def _publish_console_in_transaction(conn, cid, require_assignment=False, owner_view=False, stripe_token=None):
    from app.services import owner_terms
    owner_terms.lock(conn)
    console = one(conn, '''select owner_user_id, network_download_mbps, network_upload_mbps, network_tested_at
                           from consoles where id=%s and deleted_at is null for update''', (cid,))
    if not console:
        raise not_found()
    if console['owner_user_id']:
        # Importação local: owner usa os contratos de admin durante a inicialização.
        from .owner import require_network_test
        require_network_test(console)
    if console['owner_user_id'] and not one(conn, 'select 1 from owner_console_rates where console_id=%s', (cid,)):
        raise conflict('rate_required', 'Configure a tarifa e a duração das sessões antes de publicar.')
    if (require_assignment or console['owner_user_id']) and not one(conn, '''
        select 1 from console_game_assignments a join games g on g.id=a.game_id
        where a.console_id=%s and a.status='active' and a.ends_at>%s
          and g.deleted_at is null and g.status='published'
        for share of a, g
    ''', (cid, timeutil.now())):
        window = one(conn, '''
            select a.status, g.status game_status from console_game_assignments a
            join games g on g.id=a.game_id
            where a.console_id=%s and a.status in ('active','pending_review')
              and a.ends_at>%s and g.deleted_at is null and g.status in ('published','draft')
            order by (g.status='published') desc, a.starts_at limit 1
        ''', (cid, timeutil.now()))
        code = ('assignment_required' if not window else
                'assignment_pending_review' if window['game_status'] == 'published' else 'game_pending_review')
        raise conflict(code, game_offerings.publication_blocker(conn, cid, owner=owner_view))
    game_offerings.require_publishable(conn, cid, owner=owner_view)
    from app.services.ps5_cloud import require_publish_cloud_binding
    require_publish_cloud_binding(conn, cid, owner=owner_view)
    if console['owner_user_id'] and not owner_payouts.has_pix_key(conn, console['owner_user_id']):
        raise conflict('pix_required',
                       'Cadastre sua chave Pix em Configurações de recebimento antes de publicar o console: os repasses são feitos por Pix.'
                       if owner_view else
                       'O proprietário ainda não cadastrou uma chave Pix. Sem ela o console não pode ser publicado: os repasses são feitos por Pix.')
    from app.services import stripe_readiness
    stripe_readiness.require(conn, console['owner_user_id'], stripe_token)
    current_agent = agent_capacity.for_console(conn, cid)
    cfg = one(conn, 'select agent_id from console_connection_configs where console_id=%s', (cid,))
    target = (cfg and cfg['agent_id']) or current_agent
    for agent_id in sorted({current_agent, target} - {None}):
        agent_capacity.lock_agent(conn, agent_id)
    conn.execute('update consoles set is_published=true, agent_capacity_released=false where id=%s', (cid,))
    catalog_service.invalidate_after_commit(conn)
    published_agent = agent_capacity.for_console(conn, cid)
    if current_agent != published_agent:
        agent_capacity.validate(conn, published_agent, candidate=cid)
    audit_event(conn, 'console.published', 'consoles', cid)
    return _console_view(conn, one(conn, 'select * from consoles where id=%s', (cid,)))


@router.post('/consoles/{cid}/unpublish')
def unpublish_console(cid: uuid.UUID, p: Principal = Depends(ADMIN)):
    with tx() as conn:
        conn.execute('update consoles set is_published=false, agent_capacity_released=true where id=%s', (cid,))
        catalog_service.invalidate_after_commit(conn)
        return {'ok': True, 'message': 'Console despublicado. Reservas existentes foram mantidas; novas vendas bloqueadas.'}


class HoursIn(BaseModel):
    hours: list[dict]
    starts_at: datetime | None = None
    ends_at: datetime | None = None


@router.put('/consoles/{cid}/hours')
def set_hours(cid: uuid.UUID, body: HoursIn, p: Principal = Depends(ADMIN)):
    _deny_owner_console(cid)
    a, b = body.starts_at, body.ends_at
    update_bounds = bool({'starts_at', 'ends_at'} & body.model_fields_set)
    if (a is None) != (b is None) or (a is not None and (not a.tzinfo or not b.tzinfo or a >= b)):
        raise unprocessable('validation_error', 'Informe início e fim válidos com data, hora e fuso horário.')
    with tx() as conn:
        console = one(conn, 'select operating_starts_at, operating_ends_at from consoles where id=%s and deleted_at is null for update', (cid,))
        if not console:
            raise not_found()
        if update_bounds:
            if a and any(r['starts_at'] < a or r['ends_at'] > b for r in _future_paid(conn, console_id=cid)):
                raise conflict('affected_reservations', 'O período informado excluiria reservas existentes.')
            conn.execute('update consoles set operating_starts_at=%s, operating_ends_at=%s where id=%s', (a, b, cid))
        conn.execute('delete from console_operating_hours where console_id=%s', (cid,))
        for h in body.hours:
            try:
                wd, o, c = int(h['weekday']), time.fromisoformat(h['opens_at']), time.fromisoformat(h['closes_at'])
            except (KeyError, ValueError, TypeError):
                raise unprocessable('validation_error', 'Horário inválido.')
            if not 0 <= wd <= 6 or o >= c:
                raise unprocessable('validation_error', 'Horário inválido.')
            insert(conn, 'console_operating_hours', {'console_id': cid, 'weekday': wd, 'opens_at': o, 'closes_at': c})
    return {'ok': True}


# ================================================================== vínculos (janelas) e calendário
class AssignmentIn(BaseModel):
    console_id: uuid.UUID
    game_id: uuid.UUID
    starts_at: datetime
    ends_at: datetime
    repeat: str = 'none'        # none | daily | weekly
    occurrences: int = Field(default=1, ge=1, le=60)
    responsible_user_id: uuid.UUID | None = None
    notes: str = ''


def _check_platform(conn, console_id, game_id):
    ok = one(conn, '''select 1 from consoles c join game_platforms gp on gp.platform_id=c.platform_id
                      where c.id=%s and gp.game_id=%s''', (console_id, game_id))
    if not ok:
        raise unprocessable('platform_mismatch', 'A plataforma do console não corresponde às plataformas do jogo.')


@router.get('/assignments')
def list_assignments(console_id: uuid.UUID | None = None, game_id: uuid.UUID | None = None,
                     date_from: datetime | None = None, date_to: datetime | None = None, p: Principal = Depends(OPERATOR)):
    q = '''select a.*, g.title game_title, c.name console_name, c.owner_user_id is not null owner_console,
           (s.title_id is not null and s.detection_approved_at is not null) detection_approved
           from console_game_assignments a join games g on g.id=a.game_id
           join consoles c on c.id=a.console_id
           left join game_launch_scripts s on s.console_id=a.console_id and s.game_id=a.game_id
           where a.status='active' and c.deleted_at is null and g.deleted_at is null '''
    params: list = []
    if console_id: q += ' and a.console_id=%s'; params.append(console_id)
    if game_id: q += ' and a.game_id=%s'; params.append(game_id)
    if date_from: q += ' and a.ends_at > %s'; params.append(date_from)
    if date_to: q += ' and a.starts_at < %s'; params.append(date_to)
    with tx() as conn:
        return jsonable(all_(conn, q + ' order by a.starts_at limit 500', params))


@router.post('/assignments', status_code=201)
def create_assignment(body: AssignmentIn, p: Principal = Depends(ADMIN)):
    # Janela nova estenderia a oferta sem o dono: só ele cria (/owner). Cancelar continua com a equipe (moderação).
    with tx() as conn:
        console = one(conn, 'select owner_user_id from consoles where id=%s and deleted_at is null', (body.console_id,))
        if console and owner_program.is_active_owner(conn, console['owner_user_id']):
            raise forbidden('Somente o proprietário cria vínculos no console dele.', 'owner_window_create')
    return register_assignment(body, p.user_id)


def one_scalar_owned(console_id, owner_user_id) -> bool:
    with tx() as conn:
        return bool(one(conn, 'select 1 from consoles where id=%s and owner_user_id=%s and deleted_at is null',
                        (console_id, owner_user_id)))


def register_assignment(body: AssignmentIn, actor_id: str, owner_user_id: str | None = None):
    if body.starts_at.tzinfo is None or body.ends_at.tzinfo is None:
        raise unprocessable('validation_error', 'Informe data/hora com fuso horário.')
    if body.starts_at >= body.ends_at:
        raise unprocessable('validation_error', 'O início deve ser anterior ao fim.')
    if body.repeat not in ('none', 'daily', 'weekly'):
        raise unprocessable('validation_error', 'Recorrência inválida.')
    step = {'none': None, 'daily': timedelta(days=1), 'weekly': timedelta(days=7)}[body.repeat]
    count = 1 if step is None else body.occurrences
    group = uuid.uuid4() if count > 1 else None
    created = []
    from ..services.psapp_inventory import ensure_fresh
    if owner_user_id is not None and not one_scalar_owned(body.console_id, owner_user_id):
        raise not_found()   # posse provada ANTES de qualquer I/O sobre o console
    ensure_fresh(body.console_id)   # lista vencida: renova 1x antes da trava do console (cooldown/lock respeitados)
    try:
        with tx() as conn:
            c = one(conn, 'select * from consoles where id=%s and deleted_at is null for update', (body.console_id,))
            g = one(conn, 'select * from games where id=%s and deleted_at is null', (body.game_id,))
            if not c or not g:
                raise not_found('Console ou jogo inexistente.')
            status = 'active'
            if owner_user_id is not None:
                if str(c['owner_user_id']) != owner_user_id:
                    raise not_found()
                if c['owner_review_status'] == 'submitted':
                    raise conflict('under_review', 'Console em análise: aguarde a equipe ou cancele o envio para editar.')
                # Jogo do catálogo ou rascunho proposto pelo próprio proprietário (só vende depois de publicado).
                if g['status'] != 'published' and not (g['status'] == 'draft' and str(g['created_by']) == owner_user_id):
                    raise not_found('Jogo indisponível.')
                if c['owner_approved_at'] is not None:
                    status = 'pending_review'                  # console aprovado: a nova janela aguarda a equipe
                    conn.execute("update consoles set owner_review_status='changes_pending' where id=%s", (c['id'],))
            _check_platform(conn, body.console_id, body.game_id)
            from ..services.psapp_inventory import require_game
            require_game(conn, body.console_id, body.game_id, allow_pending=True)
            for i in range(count):
                off = step * i if step else timedelta(0)
                s, e = body.starts_at + off, body.ends_at + off
                blk = one(conn, "select 1 from blackout_windows where console_id=%s and status='active' and starts_at < %s and ends_at > %s",
                          (body.console_id, e, s))
                row = insert(conn, 'console_game_assignments', {
                    'console_id': body.console_id, 'game_id': body.game_id, 'starts_at': s, 'ends_at': e,
                    'recurrence_group_id': group, 'responsible_user_id': body.responsible_user_id or actor_id, 'status': status,
                    'notes': body.notes + (' [há manutenção/bloqueio dentro desta janela]' if blk else ''),
                    'created_by': actor_id, 'updated_by': actor_id})
                created.append(row)
    except psycopg.errors.ExclusionViolation:
        raise conflict('overlap', 'Conflito: este jogo já possui uma janela neste console em parte deste período.')
    return jsonable(created if count > 1 else created[0])


class AssignmentPatch(BaseModel):
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    notes: str | None = None
    reason: str = ''
    resolution: str | None = None


@router.patch('/assignments/{aid}')
def patch_assignment(aid: uuid.UUID, body: AssignmentPatch, p: Principal = Depends(ADMIN)):
    try:
        with tx() as conn:
            a = one(conn, "select * from console_game_assignments where id=%s and status='active' for update", (aid,))
            if not a:
                raise not_found()
            # O proprietário define a janela do console dele: a equipe não encurta nem estende o fim.
            if body.ends_at and body.ends_at != a['ends_at'] and one(
                    conn, 'select 1 from consoles where id=%s and owner_user_id is not null', (a['console_id'],)):
                raise forbidden('O fim desta janela é definido pelo proprietário do console.', 'owner_window_end')
            s, e = body.starts_at or a['starts_at'], body.ends_at or a['ends_at']
            if s >= e:
                raise unprocessable('validation_error', 'O início deve ser anterior ao fim.')
            # Reservas que deixariam de caber na nova janela
            affected = [r for r in all_(conn, """select * from reservations where assignment_id=%s and status in ('pending_payment','confirmed','active')""", (aid,))
                        if not (r['starts_at'] >= s and r['ends_at'] <= e)]
            _resolve_affected(conn, affected, body.resolution, body.reason, p.user_id)
            row = update(conn, 'console_game_assignments', aid, {k: v for k, v in {'starts_at': s, 'ends_at': e, 'notes': body.notes,
                                                                                   'updated_by': p.user_id}.items() if v is not None})
            audit_event(conn, 'assignment.changed', 'console_game_assignments', aid, reason=body.reason)
            return jsonable(row)
    except psycopg.errors.ExclusionViolation:
        raise conflict('overlap', 'Conflito com outra janela deste jogo no mesmo console.')


class ReasonIn(BaseModel):
    reason: str = Field(default='', max_length=500)
    resolution: str | None = None


def _cancel_assignment_row(conn, aid, reason, actor_id):
    # Baixa lógica: reservas e sessões históricas continuam referenciando a mesma linha.
    conn.execute("update console_game_assignments set status='cancelled', updated_by=%s where id=%s", (actor_id, aid))
    catalog_service.invalidate_after_commit(conn)
    audit_event(conn, 'assignment.cancelled', 'console_game_assignments', aid, reason=reason)


@router.delete('/assignments/{aid}')
def delete_assignment(aid: uuid.UUID, body: DeleteIn, p: Principal = Depends(ADMIN)):
    with tx() as conn:
        hint = one(conn, 'select console_id from console_game_assignments where id=%s', (aid,))
        if not hint:
            raise not_found()
        # Mesma ordem da criação de reservas e da preparação: console antes do vínculo.
        # Após a espera, as verificações abaixo enxergam reservas recém-confirmadas/criadas.
        one(conn, 'select id from consoles where id=%s for update', (hint['console_id'],))
        a = one(conn, "select * from console_game_assignments where id=%s and status='active' for update", (aid,))
        if not a:
            raise not_found()
        params = (a['console_id'], a['game_id'])
        if one(conn, """select 1 from reservations where console_id=%s and game_id=%s and ends_at > %s
                         and (status in ('confirmed','active') or (status='pending_payment'
                              and (hold_expires_at is null or hold_expires_at > %s))) limit 1""",
               (*params, timeutil.now(), timeutil.now())):
            raise conflict('assignment_has_reservations', 'Não é possível excluir o vínculo: há reserva futura ou em andamento '
                           'deste jogo neste console, incluindo pagamento pendente válido.')
        if one(conn, """select 1 from game_sessions s join reservations r on r.id=s.reservation_id
                         where s.console_id=%s and r.game_id=%s
                         and (s.status in ('ready','active') or s.agent_cleanup_pending) limit 1""", params):
            raise conflict('assignment_has_session', 'Não é possível excluir o vínculo: há sessão ativa ou liberação '
                           'de sessão em andamento deste jogo neste console.')
        if one(conn, """select 1 from console_preparations cp join reservations r on r.id=cp.reservation_id
                         where cp.console_id=%s and r.game_id=%s
                         and (cp.attempt_until > clock_timestamp() or
                              (cp.status in ('pending','ready') and r.status in ('confirmed','active'))) limit 1""", params):
            raise conflict('assignment_has_preparation', 'Não é possível excluir o vínculo: há preparação ativa '
                           'deste jogo neste console. Aguarde sua conclusão.')
        _cancel_assignment_row(conn, aid, body.reason, p.user_id)
    return {'ok': True}


@router.post('/assignments/{aid}/cancel')
def cancel_assignment(aid: uuid.UUID, body: ReasonIn, p: Principal = Depends(ADMIN)):
    with tx() as conn:
        a = one(conn, "select * from console_game_assignments where id=%s and status='active' for update", (aid,))
        if not a:
            raise not_found()
        _resolve_affected(conn, _future_paid(conn, assignment_id=aid), body.resolution, body.reason, p.user_id)
        _cancel_assignment_row(conn, aid, body.reason, p.user_id)
    return {'ok': True}


class BlackoutIn(BaseModel):
    console_id: uuid.UUID
    starts_at: datetime
    ends_at: datetime
    kind: str = 'maintenance'
    reason: str = Field(min_length=3, max_length=500)
    resolution: str | None = None


@router.get('/blackouts')
def list_blackouts(console_id: uuid.UUID | None = None, p: Principal = Depends(OPERATOR)):
    with tx() as conn:
        q = "select b.*, c.name console_name from blackout_windows b join consoles c on c.id=b.console_id where b.status='active' and b.ends_at > %s"
        params: list = [timeutil.now()]
        if console_id:
            q += ' and b.console_id=%s'
            params.append(console_id)
        return jsonable(all_(conn, q + ' order by b.starts_at', params))


@router.post('/blackouts', status_code=201)
def create_blackout(body: BlackoutIn, p: Principal = Depends(OPERATOR)):
    if body.starts_at >= body.ends_at or body.starts_at.tzinfo is None:
        raise unprocessable('validation_error', 'Período inválido.')
    with tx() as conn:
        _resolve_affected(conn, _future_paid(conn, console_id=body.console_id, start=body.starts_at, end=body.ends_at),
                          body.resolution, body.reason, p.user_id)
        row = insert(conn, 'blackout_windows', {**body.model_dump(exclude={'resolution'}), 'created_by': p.user_id})
    return jsonable(row)


@router.delete('/blackouts/{bid}')
def delete_blackout(bid: uuid.UUID, body: DeleteIn, p: Principal = Depends(OPERATOR)):
    with tx() as conn:
        if not conn.execute("update blackout_windows set status='cancelled' where id=%s and status<>'cancelled'", (bid,)).rowcount:
            raise not_found()
        audit_event(conn, 'blackout.cancelled', 'blackout_windows', bid, reason=body.reason)
    return {'ok': True}


@router.get('/calendar')
def calendar(date_from: datetime, date_to: datetime, console_id: uuid.UUID | None = None, p: Principal = Depends(OPERATOR)):
    if date_to - date_from > timedelta(days=62):
        raise bad_request('range_too_large', 'Período máximo de 62 dias.')
    cf = ' and console_id=%s' if console_id else ''
    extra = [console_id] if console_id else []
    with tx() as conn:
        consoles = all_(conn, 'select id, code, name, status, is_published from consoles where deleted_at is null' + (' and id=%s' if console_id else '') + ' order by code', extra)
        a = all_(conn, f"""select a.id, a.console_id, a.starts_at, a.ends_at, g.title, 'assignment' kind
                           from console_game_assignments a join games g on g.id=a.game_id join consoles c on c.id=a.console_id
                           where a.status='active' and c.deleted_at is null and g.deleted_at is null
                             and a.starts_at < %s and a.ends_at > %s{cf.replace('console_id', 'a.console_id')}""", [date_to, date_from, *extra])
        b = all_(conn, f"""select id, console_id, starts_at, ends_at, reason title, 'blackout' kind from blackout_windows
                           where status='active' and starts_at < %s and ends_at > %s{cf}""", [date_to, date_from, *extra])
        # Reservas que ocupam o console: sem holds vencidos (pagamento não feito) nem canceladas/expiradas.
        r = all_(conn, f"""select r.id, r.console_id, r.starts_at, r.ends_at, r.code || ' · ' || u.username title, 'reservation' kind, r.status,
                                  exists(select 1 from cancellation_requests cr where cr.reservation_id=r.id and cr.status='requested') cancel_requested
                           from reservations r join users u on u.id=r.user_id
                           where r.status in ('pending_payment','confirmed','active','completed','no_show')
                             and not (r.status='pending_payment' and r.hold_expires_at <= %s)
                             and r.starts_at < %s and r.ends_at > %s{cf.replace('console_id', 'r.console_id')}""",
                   [timeutil.now(), date_to, date_from, *extra])
    return {'consoles': jsonable(consoles), 'events': jsonable(a + b + r)}


# ================================================================== preços e cupons
def _must_be_future(v: datetime | None) -> datetime | None:
    """'Válido até' no passado criaria pacote/cupom já vencido."""
    if v is not None and v <= timeutil.now():
        raise ValueError('Valor inválido.')
    return v


class PackageIn(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    minutes: int = Field(ge=10, le=480)
    price_cents: int = Field(ge=0, le=1_000_000)
    game_id: uuid.UUID | None = None
    console_id: uuid.UUID | None = None
    platform_code: str | None = None
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    local_start_time: time | None = None
    local_end_time: time | None = None
    is_promotion: bool = False
    active: bool = True
    sort_order: int = 0

    @field_validator('valid_until')
    @classmethod
    def _future(cls, v):
        return _must_be_future(v)


@router.get('/packages')
def packages(p: Principal = Depends(OPERATOR)):
    order = 'pp.price_cents' if _money_visible(p) else 'pp.name'  # a ordem também revela os valores
    with tx() as conn:
        return _scrub(p, jsonable(all_(conn, f'''select pp.*, g.title game_title, c.name console_name, pl.code platform_code from price_packages pp
                                      left join games g on g.id=pp.game_id left join consoles c on c.id=pp.console_id
                                      left join platforms pl on pl.id=pp.platform_id order by pp.active desc, pp.minutes, {order}''')))


@router.get('/packages/owner-rates')
def package_owner_rates(p: Principal = Depends(OPERATOR)):
    """Card 503 (A20): o que vale acima dos pacotes (preço geral por minuto e preço de cada proprietário). Só leitura."""
    with tx() as conn:
        rates = all_(conn, '''select c.id console_id, c.name console_name, u.username owner_username,
                                     r.rate_unit, r.rate_cents, r.min_minutes, r.max_minutes, r.paused
                              from consoles c join users u on u.id=c.owner_user_id
                              left join owner_console_rates r on r.console_id=c.id
                              where c.deleted_at is null order by c.name''')
        general = get_settings(conn)['booking_rate_cents_per_minute']
    body = {'general_active': general > 0, 'rates': jsonable(_hide_money(p, rates, 'rate_cents', 'rate_unit'))}
    if _money_visible(p):
        body['per_minute_cents'] = general
    return body


@router.post('/packages', status_code=201)
def create_package(body: PackageIn, p: Principal = Depends(ADMIN)):
    with tx() as conn:
        data = body.model_dump(exclude={'platform_code'})
        if body.platform_code:
            pl = one(conn, 'select id from platforms where code=%s', (body.platform_code,))
            if not pl:
                raise unprocessable('invalid_platform', 'Plataforma inválida.')
            data['platform_id'] = pl['id']
        try:
            return _scrub(p, jsonable(insert(conn, 'price_packages', {**data, 'created_by': p.user_id})))
        except psycopg.errors.CheckViolation:
            raise unprocessable('validation_error', 'Dados do pacote inválidos (verifique vigência e faixa horária).')


@router.patch('/packages/{pid}')
def patch_package(pid: uuid.UUID, body: dict, p: Principal = Depends(ADMIN)):
    with tx() as conn:
        return _scrub(p, jsonable(_patch(conn, 'price_packages', pid, body, {'name', 'price_cents', 'active', 'is_promotion', 'valid_from',
                                                                             'valid_until', 'sort_order'})))


@router.delete('/packages/{pid}')
def delete_package(pid: uuid.UUID, body: DeleteIn, p: Principal = Depends(ADMIN)):
    try:
        with tx() as conn:
            if not conn.execute('delete from price_packages where id=%s', (pid,)).rowcount:
                raise not_found('Pacote não encontrado.')
            audit_event(conn, 'package.deleted', 'price_packages', pid, reason=body.reason)
    except psycopg.errors.ForeignKeyViolation:
        raise conflict('package_in_use', 'Pacote já usado em reservas; desative-o em vez de excluir.')
    return {'ok': True}


PG_INT_MAX = 2_147_483_647   # colunas integer: acima disso o banco devolveria erro 500


class CouponIn(BaseModel):
    code: str
    description: str = Field(default='', max_length=200)
    discount_type: str
    discount_value: Number = Field(gt=0, le=PG_INT_MAX)
    max_redemptions: Number | None = Field(default=None, ge=1, le=PG_INT_MAX)
    per_user_limit: Number = Field(default=1, ge=1, le=PG_INT_MAX)
    min_minutes: int | None = Field(default=None, ge=10, le=PG_INT_MAX)
    game_id: uuid.UUID | None = None
    valid_from: AwareDatetime | None = None
    valid_until: AwareDatetime | None = None
    active: bool = True
    streamer_id: uuid.UUID | None = None     # card 499: cupom de parceria

    @field_validator('valid_until')
    @classmethod
    def _future(cls, v):
        return _must_be_future(v)


class CouponPatch(BaseModel):
    """Só campos que não mudam o preço de reservas existentes: código, tipo, valor, jogo e
    duração mínima ficam como foram criados."""
    model_config = ConfigDict(extra='forbid')

    description: str = Field(default='', max_length=200)
    max_redemptions: Number | None = Field(default=None, ge=1, le=PG_INT_MAX)
    per_user_limit: Number = Field(default=1, ge=1, le=PG_INT_MAX)
    valid_until: AwareDatetime | None = None
    active: bool = True

    @field_validator('valid_until')
    @classmethod
    def _future(cls, v):
        return _must_be_future(v)


def _with_coupon_state(row: dict, used: int = 0, pending: int = 0) -> dict:
    return {**row, 'used': used, 'pending': pending,
            'state': scheduling.coupon_state(row, used + pending, timeutil.now())}


def _coupon_rows(conn, cid: uuid.UUID | None = None) -> list[dict]:
    rows = all_(conn, '''select c.*, u.used, u.pending, sm.name streamer_name from coupons c
                         left join streamers sm on sm.id=c.streamer_id
                         cross join lateral (select count(*) filter (where r.status='redeemed') used,
                                                    count(*) filter (where r.status='reserved') pending
                                             from coupon_redemptions r where r.coupon_id=c.id) u
                         where %s::uuid is null or c.id=%s order by c.created_at desc''', (cid, cid))
    return [_with_coupon_state(row, row['used'], row['pending']) for row in rows]


@router.get('/coupons')
def coupons(p: Principal = Depends(OPERATOR)):
    with tx() as conn:
        return _scrub(p, jsonable(_coupon_rows(conn)))


@router.get('/coupons/{cid}/console-check')
def check_coupon_console(cid: uuid.UUID, console_id: uuid.UUID = Query(...), p: Principal = Depends(OPERATOR)):
    security.rate_limit(f'console-check:{p.user_id}', 15, 60)
    include_reasons = _owner_match_visible(p)
    with tx(p.user_id) as conn:
        result = streamers.check_coupon_console(conn, cid, console_id, include_reasons=include_reasons)
        audit_event(conn, 'coupon.console_checked', 'coupons', cid, details={
            'route': '/admin/coupons/{cid}/console-check',
            'coupon_id': str(cid),
            'console_id': str(console_id),
            'blocked': result['blocked'],
            'reasons_exposed': include_reasons,
        })
        return jsonable(result)


def _require_finance(p: Principal, streamer_id) -> None:
    """Cupom de streamer gera comissão: exige também o menu Financeiro (card 499)."""
    if streamer_id and not _money_visible(p):
        raise forbidden()


@router.post('/coupons', status_code=201)
def create_coupon(body: CouponIn, p: Principal = Depends(ADMIN)):
    _require_finance(p, body.streamer_id)
    from ..services import stripe_readiness, owner_terms
    with tx() as read_conn:
        receiver = stripe_readiness.streamer_user(read_conn, body.streamer_id) if body.streamer_id and body.active else None
    token = stripe_readiness.prepare(receiver)
    try:
        with tx() as conn:
            owner_terms.lock(conn)
            commission = streamers.prepare_coupon(conn, body.streamer_id, body.active, token) if body.streamer_id else 0
            with settings_snapshot():   # o snapshot cobre só a validação, que lê parâmetros e não os grava
                try:
                    scheduling.check_new_coupon(conn, body.discount_type, body.discount_value, body.game_id, body.min_minutes,
                                                commission)
                except AppError as error:
                    if error.code != 'invalid_coupon' or _money_visible(p):
                        raise
                    # card 503 (A2): o limite revela o preço máximo e a parcela do proprietário
                    raise unprocessable('invalid_coupon', 'O desconto ultrapassa o limite permitido. '
                                        'Peça a quem tem acesso ao Financeiro para conferir.') from None
            row = insert(conn, 'coupons', {**body.model_dump(), 'code': body.code.strip().upper(), 'created_by': p.user_id})
            return _scrub(p, jsonable(_with_coupon_state(row)))
    except psycopg.errors.UniqueViolation as error:
        if error.diag.constraint_name == 'coupons_streamer_active_uidx':
            raise conflict('streamer_has_active_coupon', 'Este streamer já tem um cupom ativo.')
        raise conflict('code_taken', 'Código de cupom já existe.')
    except psycopg.errors.CheckViolation:
        raise unprocessable('validation_error', 'Cupom inválido (código A-Z/0-9, percentual até 100).')


@router.patch('/coupons/{cid}')
def patch_coupon(cid: uuid.UUID, body: CouponPatch, p: Principal = Depends(ADMIN)):
    data = body.model_dump(exclude_unset=True)
    from ..services import stripe_readiness, owner_terms
    with tx() as read_conn:
        prior = one(read_conn, 'select streamer_id from coupons where id=%s', (cid,))
        _require_finance(p, prior and prior['streamer_id'])
        receiver = stripe_readiness.streamer_user(read_conn, prior['streamer_id']) if (prior and prior['streamer_id'] and
                    any(key in data for key in ('active', 'valid_until', 'max_redemptions', 'per_user_limit'))) else None
    token = stripe_readiness.prepare(receiver)
    try:
        with tx() as conn:
            owner_terms.lock(conn)
            before = one(conn, 'select * from coupons where id=%s for update', (cid,))
            if not before:
                raise not_found('Cupom não encontrado.')
            _require_finance(p, before['streamer_id'])
            changed = {k: v for k, v in data.items() if before[k] != v}
            renewal = (before['active'] and 'valid_until' in changed and before['valid_until'] is not None and
                       (changed['valid_until'] is None or changed['valid_until'] > before['valid_until']))
            renewal = renewal or (before['active'] and 'max_redemptions' in changed and before['max_redemptions'] is not None and
                       (changed['max_redemptions'] is None or changed['max_redemptions'] > before['max_redemptions']))
            renewal = renewal or (before['active'] and 'per_user_limit' in changed and
                                  changed['per_user_limit'] > before['per_user_limit'])
            if before['streamer_id'] and (changed.get('active') or renewal):
                streamers.check_coupon_reactivation(conn, before, token)
            if changed:
                update(conn, 'coupons', cid, changed)
                audit_event(conn, 'coupon.updated_by_admin', 'coupons', cid, details=jsonable(
                    {'before': {k: before[k] for k in changed}, 'after': changed}))
            return _scrub(p, jsonable(_coupon_rows(conn, cid)[0]))
    except psycopg.errors.UniqueViolation:
        raise conflict('streamer_has_active_coupon', 'Este streamer já tem um cupom ativo.')


@router.delete('/coupons/{cid}')
def delete_coupon(cid: uuid.UUID, body: DeleteIn, p: Principal = Depends(ADMIN)):
    try:
        with tx() as conn:
            row = one(conn, 'select streamer_id from coupons where id=%s', (cid,))
            _require_finance(p, row and row['streamer_id'])
            if not conn.execute('delete from coupons where id=%s', (cid,)).rowcount:
                raise not_found('Cupom não encontrado.')
            audit_event(conn, 'coupon.deleted', 'coupons', cid, reason=body.reason)
    except psycopg.errors.ForeignKeyViolation:
        raise conflict('coupon_in_use', 'Cupom já usado em reservas; desative-o em vez de excluir.')
    return {'ok': True}


# ================================================================== transmissões públicas
class ChannelIn(BaseModel):
    console_id: uuid.UUID | None = None
    game_id: uuid.UUID | None = None
    provider: str
    channel_name: str | None = None
    external_url: str | None = None
    status: str = 'offline'
    privacy_mask_enabled: bool = True
    notes: str = ''


@router.get('/channels')
def channels(p: Principal = Depends(OPERATOR)):
    """Lista canais com diagnóstico: por que o canal (não) aparece na página do jogo."""
    n = timeutil.now()
    with tx() as conn:
        streams_on = bool(get_settings(conn).get('public_streams_enabled', True))
        rows = all_(conn, '''select s.*, c.name console_name, g.title game_title from streaming_channels s
                             left join consoles c on c.id=s.console_id left join games g on g.id=s.game_id order by s.created_at''')
        for r in rows:
            games = all_(conn, '''select id, title, stream_rights_allowed from games where deleted_at is null and status='published' and
                                  (id=%s or id in (select game_id from console_game_assignments where console_id=%s and status='active'
                                                   and starts_at <= %s and ends_at > %s))''', (r['game_id'], r['console_id'], n, n))
            issues = []
            if not streams_on:
                issues.append('Transmissões estão desligadas em Parâmetros.')
            if r['status'] == 'disabled':
                issues.append('Canal desativado.')
            elif r['status'] != 'live':
                issues.append('Status "offline": a página mostra "não há transmissão agora". Mude para "ao vivo".')
            if not games:
                issues.append('Nenhum jogo publicado ligado a este canal agora (escolha um jogo ou um console com vínculo ativo).')
            blocked = [g['title'] for g in games if not g['stream_rights_allowed']]
            if blocked:
                issues.append('Jogo(s) sem "Transmissão pública autorizada" (Painel → Jogos): ' + ', '.join(blocked) + '.')
            r['issues'] = issues
            r['shown_on'] = [g['title'] for g in games if g['stream_rights_allowed']] if streams_on and r['status'] != 'disabled' else []
        return jsonable(rows)


@router.post('/channels', status_code=201)
def create_channel(body: ChannelIn, p: Principal = Depends(ADMIN)):
    try:
        with tx() as conn:
            return jsonable(insert(conn, 'streaming_channels', body.model_dump()))
    except psycopg.errors.CheckViolation:
        raise unprocessable('validation_error', 'Canal inválido: informe console ou jogo; nome do canal (Twitch/Kick) ou URL https (externo).')


@router.patch('/channels/{chid}')
def patch_channel(chid: uuid.UUID, body: dict, p: Principal = Depends(OPERATOR)):
    allowed = {'status', 'privacy_mask_enabled', 'channel_name', 'external_url', 'notes'}
    # Edição completa do cadastro (plataforma, console, jogo): só administradores, como no cadastro.
    if {'provider', 'console_id', 'game_id'} & body.keys():
        if not p.has('admin'):
            raise forbidden('Somente administradores editam o cadastro da transmissão.')
        allowed |= {'provider', 'console_id', 'game_id'}
        if body.get('provider') not in (None, 'twitch', 'kick', 'external'):
            raise unprocessable('validation_error', 'Plataforma inválida.')
    with tx() as conn:
        try:
            row = _patch(conn, 'streaming_channels', chid, body, allowed)
            audit_event(conn, 'channel.updated', 'streaming_channels', chid, details={k: body[k] for k in body.keys() & allowed})
            return jsonable(row)
        except psycopg.errors.CheckViolation:
            raise unprocessable('validation_error', 'Canal inválido: informe console ou jogo; nome do canal (Twitch/Kick) ou URL https (externo).')
        except psycopg.errors.ForeignKeyViolation:
            raise unprocessable('validation_error', 'Console ou jogo inexistente.')


@router.delete('/channels/{chid}')
def delete_channel(chid: uuid.UUID, body: DeleteIn, p: Principal = Depends(ADMIN)):
    with tx() as conn:
        if not conn.execute('delete from streaming_channels where id=%s', (chid,)).rowcount:
            raise not_found()
        audit_event(conn, 'channel.deleted', 'streaming_channels', chid, reason=body.reason)
    return {'ok': True}


# ================================================================== filas, reservas, sessões
@router.get('/queues')
def queues(p: Principal = Depends(OPERATOR)):
    with tx() as conn:
        cons = all_(conn, 'select id, code, name, status from consoles where deleted_at is null order by code')
        out = []
        for c in cons:
            rows = all_(conn, '''select q.position, q.status, q.estimated_start_at, q.estimated_end_at, u.username, r.code, r.mode, r.id reservation_id
                                 from queue_entries q join users u on u.id=q.user_id join reservations r on r.id=q.reservation_id
                                 where q.console_id=%s and q.status in ('playing','next','waiting')
                                   and r.status in ('confirmed','active') and r.ends_at>%s
                                 order by q.position''', (c['id'], timeutil.now()))
            if rows:
                out.append({**jsonable(c), 'queue': jsonable(rows)})
    return out


def _paged(conn, sql: str, params: list, order: str, paged: bool, page_size: int, offset: int, limit: int, fix=lambda rows: rows):
    """Card 503 (A5): sem `paged`, a lista de sempre; com `paged`, uma página e o total (nada é cortado sem aviso)."""
    rows = all_(conn, f'{sql} order by {order} limit %s offset %s', [*params, page_size if paged else limit, offset if paged else 0])
    items = jsonable(fix(rows))
    if not paged:
        return items
    return {'items': items, 'total': one(conn, f'select count(*) n from ({sql}) counted', params)['n']}


PageSize = Query(20, ge=1, le=100)
Offset = Query(0, ge=0)


def _day_range(column: str, date_from: date | None, date_to: date | None):
    """Card 571: dias inteiros no horário de Fortaleza, o mesmo da tela. ``column`` é fixo no código, nunca do pedido."""
    sql, params = '', []
    if date_from:
        sql += f" and {column} >= (%s::date::timestamp at time zone 'America/Fortaleza')"
        params.append(date_from)
    if date_to:
        sql += f" and {column} < ((%s::date + 1)::timestamp at time zone 'America/Fortaleza')"
        params.append(date_to)
    return sql, params
RESERVATION_SORT = {'code': 'r.code', 'username': 'u.username', 'game_title': 'g.title', 'starts_at': 'r.starts_at',
                    'total_cents': 'r.total_cents', 'status': 'r.status'}


@router.get('/reservations')
def reservations(status: str | None = None, q: str = '', limit: int = Query(100, le=500), p: Principal = Depends(OPERATOR),
                 paged: bool = False, page_size: int = PageSize, offset: int = Offset,
                 date_from: date | None = None, date_to: date | None = None, sort: str = 'starts_at', direction: Literal['asc', 'desc'] = 'desc'):
    sql = '''select r.id, r.code, r.status, r.mode, r.minutes, r.starts_at, r.ends_at, r.total_cents, r.created_at, r.resolution_notes,
                    r.client_network_test, u.username, g.title game_title, c.name console_name
             from reservations r join users u on u.id=r.user_id join games g on g.id=r.game_id join consoles c on c.id=r.console_id where true'''
    params: list = []
    if status:
        sql += ' and r.status=%s'; params.append(status)
    if q:
        sql += ' and (r.code ilike %s or u.username ilike %s)'; params += [f'%{q}%', f'%{q}%']
    # o dia é o do horário de Fortaleza, o mesmo mostrado na tela
    if date_from:
        sql += " and (r.starts_at at time zone 'America/Fortaleza')::date >= %s"; params.append(date_from)
    if date_to:
        sql += " and (r.starts_at at time zone 'America/Fortaleza')::date <= %s"; params.append(date_to)
    money = _money_visible(p)
    if sort == 'total_cents' and not money:  # a ordem também revela os valores
        sort = 'starts_at'
    order = f"{RESERVATION_SORT.get(sort, 'r.starts_at')} {'asc' if direction == 'asc' else 'desc'}, r.id"
    with tx() as conn:
        fix = lambda rows: rows
        if not money:
            def fix(rows):  # card 503 (A2): somando os totais dava para refazer a receita
                return scrub_money(rows)
        return _paged(conn, sql, params, order, paged, page_size, offset, limit, fix)


class AdminCancelIn(BaseModel):
    reason: str = Field(min_length=5, max_length=500)
    refund: bool = True


@router.post('/reservations/{rid}/cancel')
def admin_cancel(rid: uuid.UUID, body: AdminCancelIn, background: BackgroundTasks, p: Principal = Depends(ADMIN)):
    with tx() as conn:
        hint = one(conn, 'select * from reservations where id=%s', (rid,))
        r = recovery.lock_reservation(conn, hint) if hint else None
        if not r or r['status'] not in ('pending_payment', 'confirmed', 'active', 'needs_resolution'):
            raise conflict('not_cancellable', 'Reserva não pode ser cancelada neste estado.')
        s = one(conn, "select * from game_sessions where reservation_id=%s and status in ('ready','active')", (rid,))
        if s:
            sessions.end_session(conn, s, 'admin', automatic_multiplayer_refund=not body.refund)
        if r['status'] == 'needs_resolution':
            conn.execute("update reservations set status='cancelled', cancel_reason=%s, cancelled_by=%s, cancelled_at=%s where id=%s",
                         (body.reason, p.user_id, timeutil.now(), rid))
            owner_settlements.refresh(conn, rid)
        else:
            scheduling.release_reservation(conn, r, 'cancelled', body.reason, p.user_id)
        pay, refundable = _refund_balance(conn, r) if body.refund else (None, 0)
        if refundable:
            payments.create_refund(conn, pay['id'], refundable, body.reason, p.user_id, staff_message=True)
        notifications.notify(conn, str(r['user_id']), 'reservation_cancelled', {'codigo': r['code']}, dedupe=f'admin_cancel:{rid}', link='/sessoes')
        audit_event(conn, 'reservation.admin_cancel', 'reservations', rid, reason=body.reason, details={'refund': body.refund})
    if not s:
        background.add_task(console_power.standby_after_cancel, r['console_id'], rid)
    return {'ok': True}


class PreparationCleanupResolutionIn(BaseModel):
    reason: str = Field(min_length=5, max_length=500)
    resolve_legacy_cleanup: StrictBool = False
    resolve_unleased_cleanup: StrictBool = False


@router.post('/reservations/{rid}/preparation-cleanup-resolution')
def admin_resolve_preparation_cleanup(rid: uuid.UUID, body: PreparationCleanupResolutionIn,
                                      p: Principal = Depends(ADMIN)):
    """Registra resolução operacional sem remarcar ou alterar pagamentos."""
    if not body.resolve_legacy_cleanup and not body.resolve_unleased_cleanup:
        raise bad_request('cleanup_resolution_required', 'Informe o tipo de limpeza a resolver.')
    with tx() as conn:
        maintenance.lock(conn, shared=True)
        hint = one(conn, 'select console_id from reservations where id=%s', (rid,))
        if not hint:
            raise not_found('Reserva não encontrada.')
        conn.execute('select id from consoles where id=%s for update', (hint['console_id'],))
        r = one(conn, 'select * from reservations where id=%s for update', (rid,))
        if not r or r['console_id'] != hint['console_id']:
            raise conflict('reservation_changed', 'Reserva alterada; tente novamente.')
        if body.resolve_unleased_cleanup:
            recovery.resolve_unleased_preparation(conn, r, body.reason, p.user_id)
        if body.resolve_legacy_cleanup:
            recovery.resolve_legacy_preparation(conn, r, body.reason, p.user_id)
    return {'ok': True}


class RescheduleIn(PreparationCleanupResolutionIn):
    start_at: datetime


@router.post('/reservations/{rid}/reschedule')
def admin_reschedule(rid: uuid.UUID, body: RescheduleIn, background: BackgroundTasks, p: Principal = Depends(ADMIN)):
    """Remarcação (ex.: pagamento tardio ou falha operacional). Valida a nova janela com o mesmo motor."""
    from ..services import stripe_readiness
    with tx() as read_conn:
        original = one(read_conn, 'select game_id, console_id from reservations where id=%s', (rid,))
    if not original:
        raise not_found('Reserva não encontrada.')
    tokens = stripe_readiness.prepare_game(original['game_id'], original['console_id'])
    with tx() as conn:
        from ..services import owner_terms
        owner_terms.lock(conn)
        maintenance.lock(conn, shared=True)
        hint = one(conn, 'select * from reservations where id=%s', (rid,))
        if hint:
            from ..services import refund_obligations
            if refund_obligations.chain_blocked(conn, rid, include_original=True):
                raise conflict('replacement_under_review', 'Há um reembolso ou contestação em análise. Confira o financeiro antes de remarcar.')
        r = recovery.lock_reservation(conn, hint) if hint else None
        if not r or r['status'] not in ('confirmed', 'needs_resolution'):
            raise conflict('not_reschedulable', 'Reserva não pode ser remarcada neste estado.')
        if r.get('player_count', 1) == 2:
            raise conflict('multiplayer_reschedule_unavailable', 'Remarcação multiplayer ainda não está disponível. Solicite o estorno integral.')
        if body.resolve_unleased_cleanup:
            recovery.resolve_unleased_preparation(conn, r, body.reason, p.user_id)
        if body.resolve_legacy_cleanup:
            recovery.resolve_legacy_preparation(conn, r, body.reason, p.user_id)
        recovery.require_preparation_cleanup(conn, r)
        payment = recovery._paid(conn, r)
        payments.require_real_credit(conn, payment)
        if payment and one(conn, """select 1 from refunds where payment_id=%s
                                   and status in ('requested','processing','completed') limit 1""", (payment['id'],)):
            raise conflict('refund_in_progress', 'Um estorno já comprometeu o crédito desta reserva.')
        slots = scheduling.find_slots(conn, r['game_id'], r['minutes'], 'scheduled', body.start_at,
                                      console_id=r['console_id'], lock=True, exclude_reservation=rid, today_only=False)
        slots = [slot for slot in slots if stripe_readiness.booking_ready(conn,
                 (owner := one(conn, 'select owner_user_id from consoles where id=%s', (slot.console_id,)))['owner_user_id'],
                 tokens.get(str(owner['owner_user_id'])))]
        if not slots:
            raise conflict('slot_unavailable', 'Horário indisponível no console original. Escolha outra data no mesmo console ou solicite o estorno.')
        sl = slots[0]
        if str(sl.console_id) != str(r['console_id']):
            raise conflict('slot_unavailable', 'A reserva deve permanecer no console original. Escolha outra data ou solicite o estorno.')
        agent_capacity.require_runtime_slot(conn, sl.console_id, sl.start, sl.blocked_until, exclude=rid)
        if one(conn, '''select 1 from console_preparations where reservation_id=%s
                        and attempt_until > clock_timestamp()''', (rid,)):
            raise conflict('console_preparing', 'Aguarde a tentativa de preparação em andamento para remarcar.')
        try:
            with conn.transaction():
                conn.execute("""update reservations set console_id=%s, assignment_id=%s, starts_at=%s, ends_at=%s, blocked_until=%s,
                                mode='scheduled', status='confirmed', confirmed_at=coalesce(confirmed_at,%s),
                                resolution_notes=%s, resolution_maintenance_start=null where id=%s""",
                             (sl.console_id, sl.assignment_id, sl.start, sl.end, sl.blocked_until, timeutil.now(), body.reason, rid))
                conn.execute('delete from console_preparations where reservation_id=%s', (rid,))
        except psycopg.errors.ExclusionViolation:
            raise conflict('slot_taken', 'Horário acabou de ser ocupado.')
        scheduling.recompute_queue(conn, sl.console_id)
        if str(r['console_id']) != sl.console_id:
            scheduling.recompute_queue(conn, r['console_id'])
        notifications.notify(conn, str(r['user_id']), 'schedule_changed', {'codigo': r['code'], 'motivo': f'Remarcada para {timeutil.fmt(sl.start)}. {body.reason}'},
                             dedupe=f'resched:{rid}:{int(sl.start.timestamp())}', link=f'/sessoes/{rid}')
        audit_event(conn, 'reservation.rescheduled', 'reservations', rid, reason=body.reason)
    background.add_task(console_power.standby_after_cancel, r['console_id'], rid)
    background.add_task(preparation.refresh_due, rid)
    return {'ok': True, 'starts_at': sl.start.isoformat()}


@router.get('/sessions')
def admin_sessions(active_only: bool = True, p: Principal = Depends(OPERATOR)):
    q = '''select s.id, s.reservation_id, s.status, s.contract_starts_at, s.contract_ends_at, s.first_connected_at, s.input_device, s.adapter_method,
                  s.end_reason, s.seconds_used, s.guest_joined_at, r.player_count, u.username, g.title, c.name console_name, r.code
           from game_sessions s join users u on u.id=s.user_id join reservations r on r.id=s.reservation_id
           join games g on g.id=r.game_id join consoles c on c.id=s.console_id'''
    with tx() as conn:
        return jsonable(all_(conn, q + (" where s.status in ('ready','active')" if active_only else '') + ' order by s.contract_starts_at desc limit 200'))


@router.get('/sessions/{sid}/video-diag')
def admin_session_video_diag(sid: uuid.UUID, p: Principal = Depends(OPERATOR)):
    from ..services import video_diag_store
    return video_diag_store.session_report(str(sid))


class TerminateIn(BaseModel):
    reason: str = Field(min_length=5, max_length=500)
    compensation: str = 'none'


@router.post('/sessions/{sid}/terminate')
def terminate(sid: uuid.UUID, body: TerminateIn, p: Principal = Depends(OPERATOR)):
    if body.compensation not in ('none', 'extension', 'reschedule', 'refund'):
        raise unprocessable('validation_error', 'Compensação inválida.')
    with tx() as conn:
        sessions.admin_terminate(conn, sid, body.reason, body.compensation)
        if body.compensation != 'none':
            s = one(conn, 'select * from game_sessions where id=%s', (sid,))
            incident = insert(conn, 'service_incidents', {'console_id': s['console_id'], 'reservation_id': s['reservation_id'], 'kind': 'other',
                                                          'description': body.reason, 'compensation': body.compensation, 'created_by': p.user_id})
            owner_settlements.refresh(conn, s['reservation_id'])
            audit_event(conn, 'incident.opened', 'service_incidents', incident['id'],
                        details={'session_id': str(sid), 'reservation_id': str(s['reservation_id'])})
    return {'ok': True}


# ================================================================== incidentes
class IncidentIn(BaseModel):
    console_id: uuid.UUID | None = None
    reservation_id: uuid.UUID | None = None
    kind: Literal['console_failure', 'stream_failure', 'agent_offline', 'platform_delay', 'other'] = 'other'
    description: str = Field(min_length=3, max_length=2000)


@router.get('/incidents')
def incidents(open_only: bool = True, p: Principal = Depends(OPERATOR)):
    with tx() as conn:
        rows = all_(conn, 'select i.*, c.name console_name, (r.owner_user_id is not null) owner_rental '
                    'from service_incidents i left join consoles c on c.id=i.console_id '
                    'left join reservations r on r.id=i.reservation_id'
                    + (' where i.resolved_at is null' if open_only else '') + ' order by i.started_at desc limit 200')
    return _scrub(p, jsonable(rows))


@router.get('/incidents/ai-status')
def incident_ai_status(p: Principal = Depends(OPERATOR)):
    from ..services import ai_incident
    with tx() as conn:
        return {'enabled': ai_incident.enabled(conn)}


@router.get('/incidents/{iid}/ai-analysis')
def incident_ai_latest(iid: uuid.UUID, p: Principal = Depends(OPERATOR)):
    from ..services import ai_incident
    with tx() as conn:
        return _scrub(p, jsonable({'analysis': ai_incident.latest(conn, iid)}))


@router.post('/incidents/{iid}/ai-analysis')
def incident_ai_analyze(iid: uuid.UUID, p: Principal = Depends(OPERATOR)):
    from ..services import ai_incident
    return _scrub(p, jsonable(ai_incident.analyze(iid, p.user_id)))


@router.get('/incidents/cloud')
def cloud_incidents(limit: int = Query(100, ge=1, le=200), p: Principal = Depends(OPERATOR)):
    with tx() as conn:
        # Só a solução aprovada do MESMO jogo + motivo + regra aparece; nunca por aproximação (MEL-0091).
        return jsonable(all_(conn, '''
            select ci.id, ci.preparation_id, ci.reservation_id, ci.console_id, ci.game_id,
                   ci.reason, ci.rule, ci.attempt, ci.outcome, ci.created_at,
                   r.code reservation_code, c.name console_name, g.title game_title,
                   sol.id solution_id, sol.guidance solution_guidance
            from ps5_cloud_incidents ci
            join reservations r on r.id=ci.reservation_id
            join consoles c on c.id=ci.console_id
            join games g on g.id=ci.game_id
            left join incident_solutions sol on sol.game_id=ci.game_id and sol.platform='PS5'
                 and sol.reason=ci.reason and sol.rule=ci.rule and sol.status='approved'
            order by ci.created_at desc
            limit %s
        ''', (limit,)))


class IncidentSolutionIn(BaseModel):
    game_id: uuid.UUID
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    rule: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] = ''
    guidance: Annotated[str, StringConstraints(strip_whitespace=True, min_length=5, max_length=2000)]


@router.get('/incidents/solutions')
def incident_solutions(p: Principal = Depends(OPERATOR)):
    with tx() as conn:
        return jsonable(all_(conn, '''
            select s.id, s.game_id, g.title game_title, s.platform, s.reason, s.rule, s.guidance, s.status,
                   s.created_at, s.approved_at, s.retired_at,
                   cu.username created_by_name, au.username approved_by_name
            from incident_solutions s
            join games g on g.id=s.game_id
            left join users cu on cu.id=s.created_by
            left join users au on au.id=s.approved_by
            order by case s.status when 'pending' then 0 when 'approved' then 1 else 2 end, s.created_at desc
            limit 300
        '''))


@router.post('/incidents/solutions', status_code=201)
def create_incident_solution(body: IncidentSolutionIn, p: Principal = Depends(ADMIN)):
    with tx() as conn:
        if not one(conn, 'select 1 from games where id=%s and deleted_at is null', (body.game_id,)):
            raise not_found('Jogo não encontrado.')
        if one(conn, "select 1 from incident_solutions where game_id=%s and platform='PS5' and reason=%s and rule=%s "
                     "and guidance=%s and status in ('pending','approved')", (body.game_id, body.reason, body.rule, body.guidance)):
            raise conflict('duplicate_solution', 'Esta orientação já está cadastrada para este jogo e motivo.')
        row = insert(conn, 'incident_solutions', {'game_id': body.game_id, 'reason': body.reason, 'rule': body.rule,
                                                  'guidance': body.guidance, 'created_by': p.user_id})
        audit_event(conn, 'incident_solution.created', 'incident_solutions', row['id'],
                    details={'game_id': str(body.game_id), 'reason': body.reason, 'rule': body.rule})
        return jsonable(row)


@router.post('/incidents/solutions/{sid}/approve')
def approve_incident_solution(sid: uuid.UUID, p: Principal = Depends(SUPER)):
    with tx() as conn:
        s = one(conn, 'select * from incident_solutions where id=%s for update', (sid,))
        if not s:
            raise not_found()
        if s['status'] != 'pending':
            raise conflict('solution_not_pending', 'Só orientações pendentes podem ser aprovadas.')
        # A aprovada anterior do mesmo jogo + motivo + regra é aposentada na mesma transação.
        conn.execute("update incident_solutions set status='retired', retired_by=%s, retired_at=now() "
                     "where game_id=%s and platform=%s and reason=%s and rule=%s and status='approved'",
                     (p.user_id, s['game_id'], s['platform'], s['reason'], s['rule']))
        row = one(conn, "update incident_solutions set status='approved', approved_by=%s, approved_at=now() "
                        "where id=%s returning *", (p.user_id, sid))
        audit_event(conn, 'incident_solution.approved', 'incident_solutions', sid,
                    details={'game_id': str(s['game_id']), 'reason': s['reason'], 'rule': s['rule']})
        return jsonable(row)


@router.post('/incidents/solutions/{sid}/retire')
def retire_incident_solution(sid: uuid.UUID, p: Principal = Depends(SUPER)):
    with tx() as conn:
        s = one(conn, 'select * from incident_solutions where id=%s for update', (sid,))
        if not s:
            raise not_found()
        if s['status'] == 'retired':
            raise conflict('solution_retired', 'A orientação já foi aposentada.')
        row = one(conn, "update incident_solutions set status='retired', retired_by=%s, retired_at=now() "
                        "where id=%s returning *", (p.user_id, sid))
        audit_event(conn, 'incident_solution.retired', 'incident_solutions', sid,
                    details={'game_id': str(s['game_id']), 'previous_status': s['status']})
        return jsonable(row)


@router.post('/incidents', status_code=201)
def create_incident(body: IncidentIn, p: Principal = Depends(OPERATOR)):
    with tx() as conn:
        data = body.model_dump()
        if body.reservation_id:
            reservation = one(conn, 'select console_id from reservations where id=%s for update', (body.reservation_id,))
            if not reservation:
                raise not_found('Reserva não encontrada.')
            if body.console_id and body.console_id != reservation['console_id']:
                raise unprocessable('invalid_console', 'O console precisa corresponder à reserva.')
            data['console_id'] = reservation['console_id']
        incident = insert(conn, 'service_incidents', {**data, 'created_by': p.user_id})
        if body.reservation_id:
            owner_settlements.refresh(conn, body.reservation_id)
        audit_event(conn, 'incident.opened', 'service_incidents', incident['id'],
                    details={'reservation_id': str(body.reservation_id) if body.reservation_id else None})
        return _scrub(p, jsonable(incident))


class ResolveIncidentIn(BaseModel):
    compensation: str = 'none'
    compensation_notes: str = ''
    refund_cents: int | None = None
    owner_fault: Literal['renter', 'console'] | None = None
    owner_approved_cents: int | None = Field(default=None, ge=0)
    confirm_active_session: bool = False


@router.post('/incidents/{iid}/resolve')
def resolve_incident(iid: uuid.UUID, body: ResolveIncidentIn, p: Principal = Depends(ADMIN)):
    if body.compensation not in ('none', 'extension', 'reschedule', 'refund'):
        raise unprocessable('validation_error', 'Compensação inválida. Escolha: sem compensação, tempo extra, remarcação ou reembolso.')
    if body.refund_cents is not None and body.refund_cents <= 0:
        raise unprocessable('validation_error', 'Valor de reembolso deve ser maior que zero.')
    with tx() as conn:
        i, r = _lock_incident_resolution(conn, iid)
        if not i:
            raise not_found()
        if i['resolved_at'] is not None:
            raise conflict('incident_resolved', 'O incidente já foi decidido.')
        owned = r and r['owner_user_id'] is not None
        if owned and (not body.owner_fault or len(body.compensation_notes.strip()) < 3):
            raise unprocessable('owner_decision_required', 'Informe a causa e justifique a decisão do incidente.')
        compensation = 'refund' if owned and body.owner_fault == 'renter' else body.compensation
        if owned and body.owner_approved_cents is not None:
            ceiling = (owner_settlements.settlement_base(r) * r['owner_share_bps'] + 5000) // 10000
            if body.owner_fault != 'console' or body.owner_approved_cents > ceiling:
                raise unprocessable('invalid_settlement_amount', 'O valor aprovado deve respeitar a parcela da reserva e a causa do incidente.')
        refund = one(conn, """select rf.* from refunds rf left join refund_obligations ob on ob.id=rf.obligation_id
            where coalesce(rf.incident_id, ob.incident_id)=%s and rf.status<>'failed'
            order by rf.created_at desc, rf.id desc limit 1""", (iid,))
        if refund and (refund.get('legacy_uncertain') or not refund.get('obligation_id')):
            raise conflict('refund_obligation_ambiguous', 'O reembolso está em análise pela equipe.')
        refund_due = refund['amount_cents'] if refund else None
        if refund and refund.get('obligation_id'):
            obligation = one(conn, 'select * from refund_obligations where id=%s for update', (refund['obligation_id'],))
            refund_due = obligation['amount_due_cents'] if obligation else None
        if refund and (compensation != 'refund' or (body.refund_cents and body.refund_cents != refund_due)):
            raise conflict('incident_refund_exists', 'Já existe um estorno para este incidente. Confira o valor antes de confirmar.')
        if refund and refund['status'] != 'completed':
            payments.refund_after_commit(conn, refund)
        if refund is None and compensation == 'refund' and i['reservation_id']:
            claimant = {}
            if r and r.get('rescheduled_from'):          # reposição: o pagamento é o da venda original
                pay, credit = refund_policy.balance(conn, r)
                claimant = {'claimant_id': r['id']}
                if pay and body.refund_cents and body.refund_cents > credit:
                    raise bad_request('invalid_amount', 'Valor de reembolso maior que o crédito desta reposição.')
            else:
                pay = one(conn, "select * from payments where reservation_id=%s and status='approved' and not is_duplicate", (i['reservation_id'],))
            if pay:
                amount = body.refund_cents or (credit if claimant else pay['amount_cents'])
                if owned and body.owner_fault == 'renter' and not claimant:
                    refunded = one(conn, '''
                        select coalesce(sum(amount_cents),0) amount from refunds
                        where payment_id=%s and status='completed'
                    ''', (pay['id'],))['amount']
                    amount = pay['amount_cents'] - refunded
                if amount > 0:
                    forced_end.require_confirmation(conn, pay['id'], amount, body.confirm_active_session)
                    refund = payments.create_refund(conn, pay['id'], amount, 'Compensação de incidente',
                                                    p.user_id, incident_id=iid, staff_message=True, **claimant)
        if refund and refund['status'] == 'completed' and refund.get('obligation_id'):
            from ..services import refund_obligations
            obligation = one(conn, 'select * from refund_obligations where id=%s for update', (refund['obligation_id'],))
            attempts = all_(conn, 'select * from refunds where obligation_id=%s order by id for update', (refund['obligation_id'],))
            if not obligation or not refund_obligations.may_release(obligation['amount_due_cents'], attempts, False, False):
                return {'ok': False, 'message': 'O estorno ainda não foi confirmado. O incidente permanece aberto.'}
        if refund is None or refund['status'] == 'completed':
            _record_incident_resolution(conn, iid, i, body, compensation, owned)
            return {'ok': True}

    if refund['status'] != 'completed':
        return {'ok': False, 'message': 'O estorno ainda não foi confirmado. O incidente permanece aberto.'}
    with tx() as conn:
        current, _ = _lock_incident_resolution(conn, iid)
        if current and current['resolved_at'] is None:
            if refund.get('obligation_id'):
                from ..services import refund_obligations
                obligation = one(conn, 'select * from refund_obligations where id=%s for update', (refund['obligation_id'],))
                attempts = all_(conn, 'select * from refunds where obligation_id=%s order by id for update', (refund['obligation_id'],))
                if not obligation or not refund_obligations.may_release(obligation['amount_due_cents'], attempts, False, False):
                    return {'ok': False, 'message': 'O estorno ainda não foi confirmado. O incidente permanece aberto.'}
            _record_incident_resolution(conn, iid, current, body, compensation, owned)
    return {'ok': True}


def _lock_incident_resolution(conn, iid):
    hint = one(conn, 'select r.* from reservations r join service_incidents i on i.reservation_id=r.id where i.id=%s', (iid,))
    reservation = recovery.lock_reservation(conn, hint) if hint else None
    incident = one(conn, 'select * from service_incidents where id=%s for update', (iid,))
    return incident, reservation


def _record_incident_resolution(conn, iid, i, body, compensation, owned):
    conn.execute('''
        update service_incidents set resolved_at=%s, compensation=%s, compensation_notes=%s,
          owner_fault=%s, owner_approved_cents=%s where id=%s
    ''', (timeutil.now(), compensation, body.compensation_notes, body.owner_fault if owned else None,
          body.owner_approved_cents if owned else None, iid))
    # Também em console da plataforma: a comissão do streamer depende do incidente resolvido (card 499).
    if i['reservation_id']:
        owner_settlements.refresh(conn, i['reservation_id'])
    audit_event(conn, 'incident.resolved', 'service_incidents', iid, reason=body.compensation_notes,
                details={'compensation': compensation, 'owner_fault': body.owner_fault})



# ================================================================== financeiro
@router.get('/payments')
def admin_payments(status: str | None = None, view: Literal['real', 'test', 'unpaid'] = 'real', p: Principal = Depends(ADMIN),
                   paged: bool = False, page_size: int = PageSize, offset: int = Offset, pending: bool = False):
    q = '''select pm.id, pm.status, pm.method, pm.provider, pm.amount_cents, pm.created_at, pm.approved_at, pm.provider_payment_id,
                  r.code reservation_code, u.username,
                  (select coalesce(sum(x.amount_cents),0) from refunds x where x.payment_id=pm.id
                   and x.status in ('requested','processing','completed')) refunded_cents,
                  (select json_build_object('title', g.title, 'console_name', c.name, 'contract_ends_at', s.contract_ends_at,
                                            'forced_end_at', s.forced_end_at)
                   from game_sessions s join games g on g.id=r.game_id join consoles c on c.id=s.console_id
                   where s.reservation_id=r.id and s.status='active' and s.first_connected_at is not null
                   and not pm.is_duplicate limit 1) live_session
           from payments pm join reservations r on r.id=pm.reservation_id join users u on u.id=pm.user_id'''
    with tx() as conn:
        scope = _report_payment_scope('pm', view)
        sql = q + ' where ' + scope + (' and pm.status=%s' if status else '')
        if pending:  # card 503 (A29): filtra antes de paginar
            sql += " and pm.status in ('created','pending')"
        return _paged(conn, sql, [status] if status else [], 'pm.created_at desc, pm.id', paged, page_size, offset, 300)


class RefundIn(BaseModel):
    amount_cents: int = Field(gt=0)
    reason: str = Field(min_length=5, max_length=500)
    intent_id: uuid.UUID | None = None
    cancellation_request_id: uuid.UUID | None = None
    obligation_id: uuid.UUID | None = None
    obligation_due_cents: int | None = Field(default=None, gt=0)
    confirm_active_session: bool = False


@router.post('/payments/{pid}/refund')
def admin_refund(pid: uuid.UUID, body: RefundIn, p: Principal = Depends(ADMIN)):
    if body.obligation_id and not body.intent_id:
        raise unprocessable('refund_intent_required', 'Informe o identificador da solicitação de reembolso.')
    with tx() as conn:
        # Card 475: a reserva fica travada até o estorno ser gravado; ninguém conecta entre a checagem e o pedido.
        payments._lock_payment_reservation(conn, pid)
        forced_end.require_confirmation(conn, pid, body.amount_cents, body.confirm_active_session)
        obligation = one(conn, 'select * from refund_obligations where id=%s and payment_id=%s',
                         (body.obligation_id, pid)) if body.obligation_id else None
        if body.obligation_id and not obligation:
            raise conflict('refund_obligation_invalid', 'Não foi possível vincular o reembolso.')
        refund = payments.create_refund(conn, pid, body.amount_cents, body.reason, p.user_id,
            intent_id=body.intent_id, cancellation_request_id=body.cancellation_request_id,
            obligation_id=body.obligation_id, incident_id=obligation['incident_id'] if obligation else None,
            claimant_id=obligation['reservation_id'] if obligation else None,
            obligation_due_cents=body.obligation_due_cents, staff_message=True)
    return jsonable(refund)


def _refund_resolution_reason_valid(reason: str) -> bool:
    """Justificativa operacional, sem email ou identificador pessoal numérico."""
    return (len(reason.strip()) >= 5 and not re.search(r'\b[^\s@]+@[^\s@]+\.[^\s@]+\b', reason)
            and not re.search(r'(?<!\d)\d{3}[. -]?\d{3}[. -]?\d{3}[- ]?\d{2}(?!\d)', reason))


def _refund_provider_evidence_valid(value: str) -> bool:
    """Referência técnica não pode conter CPF, mesmo com separadores."""
    for match in re.finditer(r'(?<!\d)\d{3}[._: -]?\d{3}[._: -]?\d{3}[._: -]?\d{2}(?!\d)', value):
        digits = [int(c) for c in match.group() if c.isdigit()]
        if len(set(digits)) == 1:
            return False
        check1 = (sum(digits[i] * (10 - i) for i in range(9)) * 10 % 11) % 10
        check2 = (sum(digits[i] * (11 - i) for i in range(10)) * 10 % 11) % 10
        if digits[-2:] == [check1, check2]:
            return False
    return True


class RefundLegacyResolutionIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    reservation_id: uuid.UUID
    incident_id: uuid.UUID | None = None
    amount_due_cents: int = Field(gt=0)
    provider_amount_cents: int = Field(gt=0)
    provider_evidence_at: AwareDatetime
    provider_evidence: str = Field(min_length=3, max_length=200, pattern=r'^[A-Za-z0-9_.:-]+$')
    confirm_no_active_reversal: StrictBool
    confirm_attempt_amount_difference: StrictBool = False
    reason: str = Field(min_length=5, max_length=500)

    @field_validator('provider_evidence')
    @classmethod
    def evidence_without_cpf(cls, value: str) -> str:
        if not _refund_provider_evidence_valid(value):
            raise ValueError('Informe somente a referência técnica do provedor.')
        return value


@router.get('/refund-obligations/legacy')
def list_refund_legacy(p: Principal = Depends(SUPER), paged: bool = False,
                       page_size: int = PageSize, offset: int = Offset):
    query = '''select rf.id, rf.payment_id, rf.reservation_id,
        coalesce(rf.incident_id, ob.incident_id) incident_id, rf.obligation_id,
        rf.status, rf.amount_cents, rf.created_at from refunds rf
        left join refund_obligations ob on ob.id=rf.obligation_id
        left join refund_obligation_resolutions rs on rs.obligation_id=rf.obligation_id
        where rf.obligation_id is null or (rf.status='failed' and rs.id is null)'''
    with tx(p.user_id) as conn:
        return _paged(conn, query, [], 'rf.created_at, rf.id', paged, page_size, offset, 300)


@router.post('/refund-obligations/legacy/{refund_id}/resolve')
def resolve_refund_legacy(refund_id: uuid.UUID, body: RefundLegacyResolutionIn, p: Principal = Depends(SUPER)):
    if (not body.confirm_no_active_reversal or not _refund_resolution_reason_valid(body.reason) or len(body.provider_evidence.strip()) < 3
            or body.provider_evidence_at > timeutil.now()
            or body.provider_amount_cents > body.amount_due_cents):
        raise unprocessable('invalid_evidence', 'Confira o comprovante, o valor e a justificativa.')
    with tx(p.user_id) as conn:
        hint = one(conn, 'select payment_id from refunds where id=%s', (refund_id,))
        if not hint:
            raise not_found('Reembolso não encontrado.')
        root = payments._lock_payment_reservation(conn, hint['payment_id'])
        pay = one(conn, 'select * from payments where id=%s for update', (hint['payment_id'],))
        refund = one(conn, 'select * from refunds where id=%s for update', (refund_id,))
        if (not pay or pay['is_duplicate'] or pay['status'] not in ('approved', 'refunded') or not refund
                or refund['status'] not in ('failed', 'completed')
                or body.provider_amount_cents > pay['amount_cents']):
            raise conflict('refund_resolution_unavailable', 'Reembolso indisponível para esta análise.')
        linked = (one(conn, 'select * from refund_obligations where id=%s for update', (refund['obligation_id'],))
                  if refund['obligation_id'] else None)
        actual_incident = refund['incident_id'] or (linked['incident_id'] if linked else None)
        if (str(actual_incident) != str(body.incident_id)
                or (refund['provider_refund_id'] and refund['provider_refund_id'].lower() != body.provider_evidence.strip().lower())):
            raise conflict('refund_resolution_unavailable', 'Reembolso indisponível para esta análise.')
        first_attempt = one(conn, """select min(created_at) earliest from refunds where payment_id=%s and
            (id=%s or (%s::uuid is not null and incident_id=%s::uuid)
             or (%s::uuid is not null and obligation_id=%s::uuid))""",
            (pay['id'], refund_id, body.incident_id, body.incident_id, refund['obligation_id'], refund['obligation_id']))
        if not first_attempt or not first_attempt['earliest'] or body.provider_evidence_at < first_attempt['earliest']:
            raise unprocessable('invalid_evidence', 'Confira a data do comprovante.')
        if one(conn, "select 1 from refunds where payment_id=%s and status in ('requested','processing') limit 1", (pay['id'],)):
            raise conflict('refund_resolution_pending', 'Há uma análise financeira pendente.')
        if one(conn, 'select 1 from refund_external_uncertainties where payment_id=%s and cleared_at is null', (pay['id'],)):
            raise conflict('refund_resolution_pending', 'Há uma análise financeira pendente.')
        if not one(conn, '''with recursive tree(id) as (select id from reservations where id=%s
            union select r.id from reservations r join tree t on r.rescheduled_from=t.id)
            select id from tree where id=%s''', (pay['reservation_id'], body.reservation_id)):
            raise conflict('refund_resolution_unavailable', 'Reembolso indisponível para esta análise.')
        if body.incident_id and not one(conn, 'select id from service_incidents where id=%s and reservation_id=%s',
                                        (body.incident_id, body.reservation_id)):
            raise conflict('refund_resolution_unavailable', 'Reembolso indisponível para esta análise.')
        verified = one(conn, """select * from refunds where payment_id=%s and lower(provider_refund_id)=lower(%s)
            and status='completed' for update""", (pay['id'], body.provider_evidence.strip()))
        verified_obligation = (one(conn, 'select incident_id from refund_obligations where id=%s',
                                   (verified['obligation_id'],)) if verified and verified['obligation_id'] else None)
        verified_incident = ((verified['incident_id'] or (verified_obligation['incident_id'] if verified_obligation else None))
                             if verified else None)
        if verified and (verified['amount_cents'] != body.provider_amount_cents
                or str(verified_incident) != str(body.incident_id)):
            raise conflict('refund_evidence_used', 'Este comprovante já foi utilizado em outra análise.')
        if refund['amount_cents'] != body.provider_amount_cents and not (verified and refund['status'] == 'failed'):
            raise unprocessable('invalid_evidence', 'Confira o valor do comprovante.')
        if not verified and refund['status'] == 'completed' and not refund['provider_refund_id']:
            verified = refund
        if pay['status'] == 'refunded' and not verified:
            raise conflict('refund_resolution_unavailable', 'Reembolso indisponível para esta análise.')
        completed = one(conn, "select coalesce(sum(amount_cents),0) amount from refunds where payment_id=%s and status='completed'", (pay['id'],))['amount']
        if not verified and completed + body.provider_amount_cents > pay['amount_cents']:
            raise conflict('refund_resolution_unavailable', 'Reembolso indisponível para esta análise.')
        obligation = None
        if refund['obligation_id']:
            obligation = one(conn, 'select * from refund_obligations where id=%s for update', (refund['obligation_id'],))
        elif verified and verified['obligation_id']:
            obligation = one(conn, 'select * from refund_obligations where id=%s for update', (verified['obligation_id'],))
        elif body.incident_id:
            obligation = one(conn, 'select * from refund_obligations where incident_id=%s for update', (body.incident_id,))
        else:
            candidates = all_(conn, '''select * from refund_obligations where payment_id=%s
                and reservation_id=%s and incident_id is null order by id for update''', (pay['id'], body.reservation_id))
            if len(candidates) > 1:
                raise conflict('refund_resolution_unavailable', 'Há mais de uma obrigação para análise no Financeiro.')
            obligation = candidates[0] if candidates else None
        if obligation and (str(obligation['payment_id']) != str(pay['id'])
                or str(obligation['reservation_id']) != str(body.reservation_id)
                or str(obligation['incident_id']) != str(body.incident_id)
                or obligation['amount_due_cents'] != body.amount_due_cents):
            raise conflict('refund_resolution_unavailable', 'Reembolso indisponível para esta análise.')
        if not obligation:
            obligation = insert(conn, 'refund_obligations', {'payment_id': pay['id'], 'reservation_id': body.reservation_id,
                'incident_id': body.incident_id, 'amount_due_cents': body.amount_due_cents})
        if refund['status'] == 'failed' and verified and refund['amount_cents'] != body.provider_amount_cents:
            if refund['amount_cents'] > obligation['amount_due_cents'] or not body.confirm_attempt_amount_difference:
                raise conflict('refund_resolution_unavailable', 'Confira o valor da tentativa antes de vinculá-la.')
        already_resolved = one(conn, 'select * from refund_obligation_resolutions where obligation_id=%s for update', (obligation['id'],))
        if already_resolved:
            if (not verified or str(verified['obligation_id']) != str(obligation['id'])
                    or already_resolved['provider_evidence'].lower() != body.provider_evidence.strip().lower()
                    or (refund['status'] != 'failed' and str(refund['id']) != str(verified['id']))):
                raise conflict('refund_evidence_used', 'Este comprovante já foi utilizado em outra análise.')
            conn.execute('update refunds set obligation_id=%s, legacy_uncertain=false where id=%s', (obligation['id'], refund_id))
            audit_event(conn, 'refund.legacy_resolved', 'refunds', refund_id, reason=body.reason.strip(),
                        details={'obligation_id': str(obligation['id']), 'linked_only': True})
            return {'ok': True}
        if body.incident_id:
            if one(conn, """select 1 from refunds where payment_id=%s and incident_id=%s and status='completed'
                and provider_refund_id is null and id<>%s limit 1""", (pay['id'], body.incident_id, refund_id)):
                raise conflict('refund_resolution_unavailable', 'Concilie primeiro a tentativa concluída sem referência.')
            conn.execute("""update refunds set obligation_id=%s, legacy_uncertain=false
                where payment_id=%s and incident_id=%s and obligation_id is null and status='completed'""",
                (obligation['id'], pay['id'], body.incident_id))
        obligation_completed = one(conn, "select coalesce(sum(amount_cents),0) amount from refunds where obligation_id=%s and status='completed'", (obligation['id'],))['amount']
        if not verified and obligation_completed + body.provider_amount_cents > obligation['amount_due_cents']:
            raise conflict('refund_resolution_unavailable', 'O valor confirmado já cobre esta obrigação.')
        if one(conn, '''select 1 from refund_obligation_resolutions where obligation_id=%s or lower(provider_evidence)=lower(%s)
            union all select 1 from refunds rf join payments pm on pm.id=rf.payment_id
            where pm.provider=%s and lower(rf.provider_refund_id)=lower(%s)
              and rf.status='completed' and rf.payment_id<>%s limit 1''',
               (obligation['id'], body.provider_evidence.strip(), pay['provider'], body.provider_evidence.strip(), pay['id'])):
            raise conflict('refund_evidence_used', 'Este comprovante já foi utilizado em outra análise.')
        if verified and verified['obligation_id'] and str(verified['obligation_id']) != str(obligation['id']):
            raise conflict('refund_evidence_used', 'Este comprovante já foi utilizado em outra análise.')
        if verified and not verified['provider_refund_id']:
            conn.execute('update refunds set provider_refund_id=%s where id=%s', (body.provider_evidence.strip(), verified['id']))
        if verified and verified['obligation_id'] is None:
            conn.execute('update refunds set obligation_id=%s, legacy_uncertain=false where id=%s',
                         (obligation['id'], verified['id']))
        conn.execute('update refunds set obligation_id=%s, legacy_uncertain=false where id=%s', (obligation['id'], refund_id))
        if refund['status'] == 'failed' and not verified:
            if body.incident_id and one(conn, "select 1 from refunds where incident_id=%s and id<>%s and status<>'failed'",
                                        (body.incident_id, refund_id)):
                conn.execute('update refunds set incident_id=null where id=%s', (refund_id,))
            refund = one(conn, 'select * from refunds where id=%s for update', (refund_id,))
            result = payments._finish_refund(conn, root, pay, refund, body.provider_evidence.strip())
            if result['status'] != 'completed':
                raise conflict('refund_resolution_unavailable', 'Reembolso indisponível para esta análise.')
        confirmed = one(conn, "select coalesce(sum(amount_cents),0) amount from refunds where obligation_id=%s and status='completed'", (obligation['id'],))['amount']
        if confirmed >= obligation['amount_due_cents']:
            insert(conn, 'refund_obligation_resolutions', {'obligation_id': obligation['id'], 'payment_id': pay['id'], 'resolved_by': p.user_id,
                'reason': body.reason.strip(), 'provider_evidence': body.provider_evidence.strip(),
                'provider_evidence_at': body.provider_evidence_at, 'provider_amount_cents': body.provider_amount_cents})
        audit_event(conn, 'refund.legacy_resolved', 'refunds', refund_id,
                    reason=body.reason.strip(), details={'obligation_id': str(obligation['id']),
                    'provider_amount_cents': body.provider_amount_cents,
                    'provider_evidence_at': body.provider_evidence_at.isoformat(), 'confirmed_no_active_reversal': True})
    return {'ok': True}


class ExternalRefundResolutionIn(RefundLegacyResolutionIn):
    obligation_id: uuid.UUID | None = None


@router.post('/payments/{payment_id}/external-refund')
def record_external_refund(payment_id: uuid.UUID, body: ExternalRefundResolutionIn, p: Principal = Depends(SUPER)):
    """Registra confirmação existente, sem solicitar outra devolução ao provedor."""
    if (not body.confirm_no_active_reversal or not _refund_resolution_reason_valid(body.reason)
            or body.provider_evidence_at > timeutil.now() or body.provider_amount_cents > body.amount_due_cents):
        raise unprocessable('invalid_evidence', 'Confira o comprovante, o valor e a justificativa.')
    with tx(p.user_id) as conn:
        hint = one(conn, '''select pm.*, u.revision, u.detected_at,
            (select coalesce(sum(amount_cents),0) from refunds rf
             where rf.payment_id=pm.id and rf.status='completed') refunded
            from payments pm join refund_external_uncertainties u on u.payment_id=pm.id
            where pm.id=%s and u.cleared_at is null''', (payment_id,))
        mp_config = payments._effective_mp_config(conn) if hint and hint['provider'] == 'mercadopago' else None
    if (not hint or hint['provider'] not in ('stripe', 'mercadopago') or hint['status'] != 'approved'
            or hint['is_duplicate'] or body.provider_evidence_at < hint['created_at']
            or hint['refunded'] + body.provider_amount_cents > hint['amount_cents']):
        raise conflict('refund_resolution_unavailable', 'Pagamento indisponível para esta análise.')
    confirmed = False
    if hint['provider'] == 'stripe':
        confirmed = stripe_gateway.confirm_external_refund(str(payment_id), hint['provider_payment_id'],
            body.provider_evidence, body.provider_amount_cents, hint['refunded'] + body.provider_amount_cents)
    elif mp_config and hint['provider_environment'] == mp_config.environment and hint['provider_payment_id']:
        provider = payments.get_provider('mercadopago', mp_config)
        info = provider.get_payment(hint['provider_payment_id'])
        confirmed = bool(info and info.provider_payment_id == hint['provider_payment_id']
            and str(info.external_reference) == str(payment_id) and info.raw_status in ('approved', 'refunded')
            and info.amount_cents == hint['amount_cents']
            and info.refunded_cents == hint['refunded'] + body.provider_amount_cents
            and provider.confirm_external_refund(hint['provider_payment_id'], body.provider_evidence, body.provider_amount_cents))
    if not confirmed:
        raise conflict('refund_resolution_unavailable', 'Pagamento indisponível para esta análise.')
    from ..services import refund_obligations
    with tx(p.user_id) as conn:
        reservations, chain_payments = refund_obligations.lock_chain(conn, hint['reservation_id'])
        pay = next((row for row in chain_payments if str(row['id']) == str(payment_id)), None)
        uncertainty = one(conn, 'select * from refund_external_uncertainties where payment_id=%s for update', (payment_id,))
        totals = one(conn, '''select coalesce(sum(amount_cents) filter (where status='completed'),0) refunded,
            coalesce(bool_or(status in ('requested','processing')),false) pending from refunds where payment_id=%s''', (payment_id,))
        if (not pay or pay['status'] != 'approved' or pay['provider'] != hint['provider']
                or pay['provider_payment_id'] != hint['provider_payment_id'] or pay['amount_cents'] != hint['amount_cents']
                or pay['provider_environment'] != hint['provider_environment']
                or (mp_config is not None and payments._effective_mp_config(conn) != mp_config)
                or not uncertainty or uncertainty['cleared_at'] is not None or uncertainty['revision'] != hint['revision']
                or uncertainty['detected_at'] != hint['detected_at'] or totals['pending'] or totals['refunded'] != hint['refunded']
                or any(row['status'] == 'charged_back' for row in chain_payments)):
            raise conflict('refund_resolution_pending', 'Há uma análise financeira pendente.')
        chain_ids = [row['id'] for row in chain_payments]
        if one(conn, "select 1 from refunds where payment_id=any(%s) and status in ('requested','processing') limit 1", (chain_ids,)):
            raise conflict('refund_resolution_pending', 'Há uma análise financeira pendente.')
        if not any(str(row['id']) == str(body.reservation_id) for row in reservations):
            raise conflict('refund_resolution_unavailable', 'Reserva indisponível para esta análise.')
        if body.incident_id and not one(conn, 'select id from service_incidents where id=%s and reservation_id=%s',
                                        (body.incident_id, body.reservation_id)):
            raise conflict('refund_resolution_unavailable', 'Incidente indisponível para esta análise.')
        if one(conn, '''select 1 from refund_obligation_resolutions where lower(provider_evidence)=lower(%s)
            union all select 1 from refunds where lower(provider_refund_id)=lower(%s) limit 1''',
               (body.provider_evidence, body.provider_evidence)):
            raise conflict('refund_evidence_used', 'Este comprovante já foi utilizado em outra análise.')
        if one(conn, 'select 1 from refunds where payment_id=%s and (obligation_id is null or legacy_uncertain) limit 1', (payment_id,)):
            raise conflict('refund_resolution_pending', 'Há uma análise financeira pendente.')
        obligation = (one(conn, 'select * from refund_obligations where id=%s for update', (body.obligation_id,))
                      if body.obligation_id else
                      one(conn, 'select * from refund_obligations where incident_id=%s for update', (body.incident_id,))
                      if body.incident_id else None)
        if body.obligation_id and not obligation:
            raise conflict('refund_resolution_unavailable', 'Obrigação indisponível para esta análise.')
        if not obligation and not body.incident_id and one(conn, '''select 1 from refund_obligations
            where payment_id=%s and reservation_id=%s and incident_id is null limit 1''',
            (payment_id, body.reservation_id)):
            raise conflict('refund_resolution_unavailable', 'Obrigação indisponível para esta análise.')
        if obligation:
            if (str(obligation['payment_id']) != str(payment_id) or str(obligation['reservation_id']) != str(body.reservation_id)
                    or str(obligation['incident_id']) != str(body.incident_id) or obligation['amount_due_cents'] != body.amount_due_cents
                    or one(conn, 'select 1 from refund_obligation_resolutions where obligation_id=%s', (obligation['id'],))):
                raise conflict('refund_resolution_unavailable', 'Obrigação indisponível para esta análise.')
            done = one(conn, "select coalesce(sum(amount_cents),0) amount from refunds where obligation_id=%s and status='completed'", (obligation['id'],))['amount']
            if done + body.provider_amount_cents > obligation['amount_due_cents']:
                raise conflict('refund_resolution_unavailable', 'Valor indisponível para esta análise.')
        else:
            if body.amount_due_cents > pay['amount_cents'] - totals['refunded']:
                raise conflict('refund_resolution_unavailable', 'Valor indisponível para esta análise.')
            obligation = insert(conn, 'refund_obligations', {'payment_id': payment_id, 'reservation_id': body.reservation_id,
                'incident_id': body.incident_id, 'amount_due_cents': body.amount_due_cents})
        refund = insert(conn, 'refunds', {'payment_id': payment_id, 'reservation_id': pay['reservation_id'],
            'obligation_id': obligation['id'], 'legacy_uncertain': False, 'amount_cents': body.provider_amount_cents,
            'reason': body.reason.strip(), 'status': 'processing', 'requested_by': p.user_id})
        root = next(row for row in reservations if str(row['id']) == str(pay['reservation_id']))
        result = payments._finish_refund(conn, root, pay, refund, body.provider_evidence)
        if result['status'] != 'completed':
            raise conflict('refund_resolution_unavailable', 'Reembolso indisponível para esta análise.')
        confirmed = one(conn, "select coalesce(sum(amount_cents),0) amount from refunds where obligation_id=%s and status='completed'", (obligation['id'],))['amount']
        if confirmed >= obligation['amount_due_cents']:
            insert(conn, 'refund_obligation_resolutions', {'obligation_id': obligation['id'], 'payment_id': payment_id,
                'resolved_by': p.user_id, 'reason': body.reason.strip(), 'provider_evidence': body.provider_evidence,
                'provider_evidence_at': body.provider_evidence_at, 'provider_amount_cents': body.provider_amount_cents})
        conn.execute('update refund_external_uncertainties set cleared_at=%s where payment_id=%s', (timeutil.now(), payment_id))
        audit_event(conn, 'refund.legacy_resolved', 'refunds', refund['id'], reason=body.reason.strip(),
                    details={'obligation_id': str(obligation['id']), 'external_refund': True})
    return {'ok': True}


class RefundUncertaintyResolutionIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    provider_refunded_cents: int = Field(ge=0)
    provider_evidence: str = Field(min_length=3, max_length=200, pattern=r'^[A-Za-z0-9_.:-]+$')
    provider_evidence_at: AwareDatetime
    reason: str = Field(min_length=5, max_length=500)
    confirm_no_active_reversal: StrictBool

    @field_validator('provider_evidence')
    @classmethod
    def evidence_without_cpf(cls, value: str) -> str:
        if not _refund_provider_evidence_valid(value):
            raise ValueError('Informe somente a referência técnica do provedor.')
        return value


@router.post('/refund-obligations/uncertainties/{payment_id}/resolve')
def resolve_refund_uncertainty(payment_id: uuid.UUID, body: RefundUncertaintyResolutionIn, p: Principal = Depends(SUPER)):
    if not body.confirm_no_active_reversal or not _refund_resolution_reason_valid(body.reason) or body.provider_evidence_at > timeutil.now():
        raise unprocessable('invalid_evidence', 'Confira o comprovante e a justificativa.')
    with tx(p.user_id) as conn:
        hint = one(conn, '''select pm.provider, pm.provider_payment_id, pm.provider_environment, pm.amount_cents, u.revision
            from payments pm join refund_external_uncertainties u on u.payment_id=pm.id
            where pm.id=%s and u.cleared_at is null''', (payment_id,))
        mp_config = payments._effective_mp_config(conn) if hint and hint['provider'] == 'mercadopago' else None
    # Verificação externa fora das travas; a revisão é revalidada depois da consulta.
    confirmed = False
    if hint and hint['provider'] == 'stripe':
        confirmed = stripe_gateway.confirm_no_active_reversal(str(payment_id), hint['provider_payment_id'], body.provider_refunded_cents)
    elif (hint and hint['provider'] == 'mercadopago' and hint['provider_payment_id'] and mp_config
          and hint['provider_environment'] == mp_config.environment):
        info = payments.get_provider('mercadopago', mp_config).get_payment(hint['provider_payment_id'])
        confirmed = bool(info and info.provider_payment_id == hint['provider_payment_id']
                         and str(info.external_reference) == str(payment_id) and info.raw_status == 'approved'
                         and info.amount_cents == hint['amount_cents'] and info.refunded_cents == body.provider_refunded_cents)
    if not confirmed:
        raise conflict('refund_resolution_unavailable', 'Pagamento indisponível para esta análise.')
    with tx(p.user_id) as conn:
        root = payments._lock_payment_reservation(conn, payment_id)
        pay = one(conn, 'select * from payments where id=%s for update', (payment_id,))
        if (not root or not pay or pay['is_duplicate'] or pay['status'] != 'approved'
                or pay['provider'] != hint['provider'] or pay['provider_environment'] != hint['provider_environment']
                or (mp_config is not None and payments._effective_mp_config(conn) != mp_config)):
            raise conflict('refund_resolution_unavailable', 'Pagamento indisponível para esta análise.')
        uncertainty = one(conn, 'select * from refund_external_uncertainties where payment_id=%s for update', (payment_id,))
        if (not uncertainty or uncertainty['cleared_at'] is not None or uncertainty['revision'] != hint['revision']
                or pay['provider_payment_id'] != hint['provider_payment_id']
                or body.provider_evidence_at < uncertainty['detected_at']):
            raise conflict('refund_resolution_unavailable', 'Comprovante indisponível para esta análise.')
        totals = one(conn, """select coalesce(sum(amount_cents) filter (where status='completed'),0) refunded,
            coalesce(bool_or(status in ('requested','processing')),false) pending from refunds where payment_id=%s""", (payment_id,))
        if totals['pending'] or totals['refunded'] != body.provider_refunded_cents:
            raise conflict('refund_resolution_pending', 'Há uma análise financeira pendente.')
        conn.execute('update refund_external_uncertainties set cleared_at=%s where payment_id=%s', (timeutil.now(), payment_id))
        audit_event(conn, 'refund.external_uncertainty_resolved', 'payments', payment_id,
            reason=body.reason.strip(), details={'provider_evidence': body.provider_evidence,
                'provider_evidence_at': body.provider_evidence_at.isoformat(),
                'provider_refunded_cents': body.provider_refunded_cents, 'confirmed_no_active_reversal': True})
    return {'ok': True}


@router.post('/payments/{pid}/reconcile')
def reconcile(pid: uuid.UUID, p: Principal = Depends(ADMIN)):
    with tx() as conn:
        pay = one(conn, 'select * from payments where id=%s', (pid,))
    if not pay:
        raise not_found()
    if pay['provider'] != 'mercadopago':
        return {'status': pay['status'], 'message': 'Nada a conciliar.'}
    return {'status': payments.reconcile_payment(pay)}


@router.get('/refunds')
def refunds(view: Literal['real', 'test', 'unpaid'] = 'real', p: Principal = Depends(ADMIN),
            paged: bool = False, page_size: int = PageSize, offset: int = Offset):
    with tx() as conn:
        scope = _report_payment_scope('pm', view)
        return _paged(conn, f'''select rf.*, r.code reservation_code,
                                case when ob.id is not null and rs.id is null then greatest(0, ob.amount_due_cents -
                                  coalesce((select sum(x.amount_cents) from refunds x where x.obligation_id=ob.id
                                    and x.status='completed'), 0)) else 0 end retry_remaining_cents
                                from refunds rf join reservations r on r.id=rf.reservation_id
                                join payments pm on pm.id=rf.payment_id
                                left join refund_obligations ob on ob.id=rf.obligation_id
                                left join refund_obligation_resolutions rs on rs.obligation_id=ob.id
                                where {scope}''', [], 'rf.created_at desc, rf.id', paged, page_size, offset, 300)


@router.get('/webhooks')
def webhooks(p: Principal = Depends(ADMIN)):
    with tx() as conn:
        return jsonable(all_(conn, 'select id, provider, topic, resource_id, signature_valid, processing_status, error, received_at from webhook_events order by received_at desc limit 200'))


@router.get('/cancellation-requests')
def cancel_requests(p: Principal = Depends(ADMIN)):
    with tx() as conn:
        rows = all_(conn, '''select cr.*, r.code, r.starts_at, r.status reservation_status,
                                    r.created_at reservation_created_at, r.total_cents, u.username
                             from cancellation_requests cr
                             join reservations r on r.id=cr.reservation_id join users u on u.id=cr.user_id
                             order by (cr.status='requested') desc, cr.created_at desc limit 200''')
        st = get_settings(conn)
        for row in rows:   # card 657: sugestão da regra para os pedidos abertos; a tela não calcula
            if row['status'] != 'requested':
                continue
            r = one(conn, 'select * from reservations where id=%s', (row['reservation_id'],))
            facts = refund_policy.load(conn, r)
            quote = refund_policy.evaluate(r, facts, row['created_at'], st)
            row.update(policy_band=quote.band, policy_refund_cents=quote.refund_cents,
                       policy_text=quote.message, refundable_cents=facts.refundable_cents)
        return jsonable(rows)


class DecideIn(BaseModel):
    approve: bool
    notes: str = Field(min_length=3, max_length=1000)
    refund_cents: int | None = Field(default=None, ge=0)


@router.post('/cancellation-requests/{crid}/decide')
def decide(crid: uuid.UUID, body: DecideIn, background: BackgroundTasks, p: Principal = Depends(ADMIN)):
    ended_session_id = None
    with tx() as conn:
        hint = one(conn, "select * from cancellation_requests where id=%s and status='requested'", (crid,))
        if not hint:
            raise not_found()
        # Mesma ordem do cancelamento do jogador: reserva (e origem, e pagamentos) antes do pedido.
        r = one(conn, 'select * from reservations where id=%s', (hint['reservation_id'],))
        r = (recovery.lock_reservation(conn, r) if r.get('rescheduled_from')
             else one(conn, 'select * from reservations where id=%s for update', (r['id'],)))
        cr = one(conn, "select * from cancellation_requests where id=%s and status='requested' for update", (crid,))
        if not cr:
            raise not_found()
        pay, refundable = _refund_balance(conn, r) if body.approve else (None, 0)
        amount = body.refund_cents
        if body.approve and amount is None:
            amount = refundable                          # nunca devolve de novo o que já foi devolvido
        if body.approve and pay and amount > refundable:  # reposição: teto é o crédito dela
            raise bad_request('invalid_amount', 'Valor de reembolso inválido.')
        conn.execute('update cancellation_requests set status=%s, decided_by=%s, decided_at=%s, decision_notes=%s, refund_cents=%s where id=%s',
                     ('approved' if body.approve else 'denied', p.user_id, timeutil.now(), body.notes, amount, crid))
        if body.approve:
            active_session = one(
                conn,
                "select * from game_sessions where reservation_id=%s and status in ('ready','active') order by created_at desc limit 1",
                (r['id'],),
            )
            if active_session:
                sessions.end_session(conn, active_session, 'admin',
                                     automatic_multiplayer_refund=body.refund_cents == 0)
                ended_session_id = active_session['id']
            if r['status'] in ('confirmed', 'pending_payment') or (r['status'] == 'active' and not active_session):
                scheduling.release_reservation(conn, r, 'cancelled', cr['reason'], p.user_id)
            if pay and amount > 0:
                payments.create_refund(conn, pay['id'], amount, body.notes, p.user_id, cancellation_request_id=crid, staff_message=True)
                if body.refund_cents is not None:
                    preparation.notify_staff(conn, 'staff_incident', {
                        'incidente': 'Estorno parcial definido pela operação',
                        'detalhe': f"Reserva {r['code']}: verificar eventual saldo de recuperação."},
                        dedupe=f'partial-cancellation-review:{crid}', link='/admin/reservas')
        owner_settlements.refresh(conn, r['id'])
        notifications.notify(conn, str(cr['user_id']), 'cancellation_decided',
                             {'codigo': r['code'], 'decisao': 'aprovada' if body.approve else 'negada', 'observacao': body.notes},
                             dedupe=f'cancel_decided:{crid}', link='/sessoes')
    if ended_session_id:
        background.add_task(sessions.dispatch_agent_cleanup, ended_session_id)
    if body.approve:
        background.add_task(console_power.standby_after_cancel, r['console_id'], r['id'])
    return {'ok': True}


# ================================================================== usuários e papéis
@router.get('/users')
def users(q: str = '', role: str = '', status: str = '', p: Principal = Depends(OPERATOR),
          paged: bool = False, page_size: int = PageSize, offset: int = Offset,
          date_from: date | None = None, date_to: date | None = None):
    days, day_params = _day_range('u.created_at', date_from, date_to)
    def mask(rows):
        if not p.has('admin'):
            for r in rows:  # operador vê dados mínimos
                r['email'] = r['email'][:2] + '***@' + r['email'].split('@')[-1]
                r['full_name'] = r['full_name'].split(' ')[0]
        return rows

    with tx() as conn:
        return _paged(conn, '''select u.id, u.username, u.full_name, u.email, u.status, u.created_at, u.last_login_at, u.owner_interest_at,
                                    u.booking_blocked_at, u.booking_block_reason,
                                    array(select c.name from consoles c where c.owner_user_id=u.id and c.deleted_at is null
                                          order by c.name) owned_consoles,
                                    coalesce((select array_agg(r.code) from role_assignments ra join roles r on r.id=ra.role_id
                                              where ra.user_id=u.id and ra.revoked_at is null), '{}') roles
                             from users u where u.deleted_at is null and (u.username ilike %s or u.email ilike %s or u.full_name ilike %s)
                               and (%s='' or u.status=%s)
                               and (%s='' or exists (select 1 from role_assignments ra join roles r on r.id=ra.role_id
                                    where ra.user_id=u.id and ra.revoked_at is null and r.code=%s))''' + days,
                      [*(f'%{q.strip()}%',) * 3, status, status, role, role, *day_params],
                      'u.created_at desc, u.id', paged, page_size, offset, 100, mask)


@router.get('/users/{uid}')
def user_detail(uid: uuid.UUID, p: Principal = Depends(ADMIN)):
    with tx() as conn:
        u = one(conn, '''select id, username, full_name, email, status, email_verified_at, created_at, last_login_at, suspended_reason
                         from users where id=%s''', (uid,))
        if not u:
            raise not_found()
        u = jsonable(u)
        u['reservations'] = jsonable(all_(conn, 'select code, status, starts_at, total_cents from reservations where user_id=%s order by starts_at desc limit 50', (uid,)))
        u['payments'] = jsonable(all_(conn, 'select status, amount_cents, created_at from payments where user_id=%s order by created_at desc limit 50', (uid,)))
        u['roles'] = [r['code'] for r in all_(conn, 'select r.code from role_assignments ra join roles r on r.id=ra.role_id where ra.user_id=%s and ra.revoked_at is null', (uid,))]
        audit_event(conn, 'user.viewed_by_admin', 'users', uid)
    return _scrub(p, u)


class SuspendIn(BaseModel):
    suspend: bool
    reason: str = Field(min_length=5, max_length=500)


@router.delete('/users/{uid}')
def delete_user(uid: uuid.UUID, body: DeleteIn, p: Principal = Depends(SUPER)):
    if str(uid) == p.user_id:
        raise bad_request('self', 'Você não pode excluir a própria conta.')
    # Barreira exclusiva: nenhuma reserva ou sessão nasce entre a conferência e a retirada dos consoles.
    with tx(p.user_id, exclusive_lifecycle=True) as conn:
        # Serializa exclusões e alterações de papéis que afetam a existência de administradores.
        conn.execute('select pg_advisory_xact_lock(%s)', (8162026,))
        target = one(conn, '''select id, status, email, email_verified_at from users
                              where id=%s and deleted_at is null for update''', (uid,))
        if not target:
            raise not_found()
        roles = {r['code'] for r in all_(conn, '''
            select r.code from role_assignments a join roles r on r.id=a.role_id
            where a.user_id=%s and a.revoked_at is null
        ''', (uid,))}
        for role in roles & {'admin', 'superadmin'}:
            levels = ['admin', 'superadmin'] if role == 'admin' else ['superadmin']
            if target['status'] == 'active' and not one(conn, '''
                select 1 from role_assignments a join roles r on r.id=a.role_id join users u on u.id=a.user_id
                where u.id<>%s and u.deleted_at is null and u.status='active'
                  and a.revoked_at is null and r.code=any(%s)
            ''', (uid, levels)):
                raise conflict('last_admin', 'A conta é a última com este nível de administração.')
        from ..services.account_deletion import impediments
        blocks = impediments(conn, str(uid))
        if blocks:
            raise conflict('user_in_use', 'Resolva as pendências antes do desligamento administrativo.', impediments=blocks)
        retire_owner_consoles(conn, str(uid), body.reason)
        streamers.release_account(conn, str(uid), target['email'],   # card 597: mesmo tratamento da exclusão LGPD
                                  email_verified=target['email_verified_at'] is not None)
        conn.execute('update role_assignments set revoked_at=%s, revoked_by=%s where user_id=%s and revoked_at is null',
                     (timeutil.now(), p.user_id, uid))
        # card 610: nome público e Google ficam livres; e-mail, nome completo e histórico permanecem.
        conn.execute("update users set deleted_at=%s, status='suspended', suspended_reason=%s, username=%s where id=%s",
                     (timeutil.now(), body.reason, deleted_identity.free_username(conn), uid))
        deleted_identity.unlink_google(conn, str(uid))
        conn.execute("update auth_sessions set revoked_at=%s, revoked_reason='deleted' where user_id=%s and revoked_at is null",
                     (timeutil.now(), uid))
        audit_event(conn, 'user.deleted', 'users', uid, reason=body.reason)
    return {'ok': True}


@router.post('/users/{uid}/suspension')
def suspend(uid: uuid.UUID, body: SuspendIn, p: Principal = Depends(ADMIN)):
    if str(uid) == p.user_id:
        raise bad_request('self', 'Você não pode suspender a própria conta.')
    with tx() as conn:
        conn.execute('select pg_advisory_xact_lock(%s)', (8162026,))
        target_roles = {r['code'] for r in all_(conn, 'select r.code from role_assignments ra join roles r on r.id=ra.role_id where ra.user_id=%s and ra.revoked_at is null', (uid,))}
        if 'superadmin' in target_roles and not p.has('superadmin'):
            raise forbidden()
        conn.execute('update users set status=%s, suspended_reason=%s where id=%s',
                     ('suspended' if body.suspend else 'active', body.reason if body.suspend else None, uid))
        if body.suspend:
            conn.execute("update auth_sessions set revoked_at=%s, revoked_reason='suspended' where user_id=%s and revoked_at is null", (timeutil.now(), uid))
        audit_event(conn, 'user.suspended' if body.suspend else 'user.reactivated', 'users', uid, reason=body.reason)
    return {'ok': True}


class BookingBlockIn(BaseModel):
    blocked: bool
    reason: str = Field(default='', max_length=300)


@router.post('/users/{uid}/booking-block')
def booking_block(uid: uuid.UUID, body: BookingBlockIn, p: Principal = Depends(ADMIN)):
    """AUD-0007: libera (ou pausa) novas reservas de um usuário, p.ex. após análise de chargeback."""
    with tx() as conn:
        if not one(conn, 'select 1 from users where id=%s', (uid,)):
            raise not_found('Usuário não encontrado.')
        if body.blocked:
            conn.execute('update users set booking_blocked_at=%s, booking_block_reason=%s where id=%s',
                         (timeutil.now(), body.reason or 'Pausa manual da equipe', uid))
        else:
            conn.execute('update users set booking_blocked_at=null, booking_block_reason=null where id=%s', (uid,))
        audit_event(conn, 'user.booking_blocked' if body.blocked else 'user.booking_unblocked', 'users', uid, reason=body.reason)
    return {'ok': True}


class RoleIn(BaseModel):
    role: str
    grant: bool


def permission_catalog() -> list[dict]:
    items = [{'key': menu_key(section), 'label': label, 'kind': 'menu', 'minimum': minimum}
             for section, label, minimum in ADMIN_MENUS.values()]
    items.extend({'key': f'level:{level}', 'label': label, 'kind': 'level', 'minimum': level}
                 for level, label in [('operator', 'Operador'), ('admin', 'Administrador'),
                                      ('superadmin', 'Superadministrador')])
    for route in (*router.routes, *psn_accounts.router.routes):
        path = route.path
        minimum = next((dep.call.minimum_role for dep in route.dependant.dependencies
                        if hasattr(dep.call, 'minimum_role')), None)
        if minimum:
            items.extend({'key': action_key(method, path), 'label': f'{method} {path}',
                          'kind': 'action', 'minimum': minimum, 'menu': route_menu(path)}
                         for method in sorted(route.methods))
    return items


class PermissionIn(BaseModel):
    version: int = Field(ge=0)
    overrides: dict[str, StrictBool] = Field(max_length=250)
    profile_id: uuid.UUID | None = None


@router.get('/users/{uid}/permissions')
def get_permissions(uid: uuid.UUID, p: Principal = Depends(SUPER)):
    with tx() as conn:
        if not one(conn, 'select id from users where id=%s and deleted_at is null', (uid,)):
            raise not_found()
        saved = one(conn, 'select version, overrides, profile_id from user_permissions where user_id=%s', (uid,))
        profiles = all_(conn, 'select id, name, role_code from permission_profiles order by role_code nulls last, name')
    catalog = permission_catalog()
    known = {entry['key'] for entry in catalog}
    saved = saved or {'version': 0, 'overrides': {}, 'profile_id': None}
    return {'version': saved['version'], 'overrides': {k: v for k, v in saved['overrides'].items() if k in known},
            'profile_id': str(saved['profile_id']) if saved['profile_id'] else None,
            'profiles': jsonable(profiles), 'catalog': catalog}


@router.put('/users/{uid}/permissions')
def set_permissions(uid: uuid.UUID, body: PermissionIn, p: Principal = Depends(SUPER)):
    if str(uid) == p.user_id:
        raise forbidden('As permissões da própria conta devem ser editadas por outro superadmin.')
    catalog = {entry['key'] for entry in permission_catalog()}
    if body.overrides.keys() - catalog:
        raise unprocessable('invalid_permission', 'Uma ou mais permissões são desconhecidas.')
    with tx(p.user_id) as conn:
        if not one(conn, 'select id from users where id=%s and deleted_at is null for update', (uid,)):
            raise not_found()
        saved = one(conn, 'select version, overrides, profile_id from user_permissions where user_id=%s', (uid,))
        version = saved['version'] if saved else 0
        if version != body.version:
            raise conflict('permissions_changed', 'As permissões mudaram. Reabra o cadastro para atualizar.')
        if body.profile_id and not one(conn, 'select 1 from permission_profiles where id=%s and role_code is null', (body.profile_id,)):
            raise unprocessable('invalid_profile', 'Perfil de permissão inválido.')
        old = saved['overrides'] if saved else {}
        old_profile = saved['profile_id'] if saved else None
        if old == body.overrides and old_profile == body.profile_id:
            return {'version': version, 'overrides': old}
        conn.execute('''
            insert into user_permissions(user_id, version, overrides, profile_id) values (%s, %s, %s, %s)
            on conflict (user_id) do update set version=excluded.version, overrides=excluded.overrides, profile_id=excluded.profile_id
        ''', (uid, version + 1, Jsonb(body.overrides), body.profile_id))
        audit_event(conn, 'user.permissions_changed', 'users', uid,
                    details={'previous': old, 'current': body.overrides,
                             'profile_id': str(body.profile_id) if body.profile_id else None})
    return {'version': version + 1, 'overrides': body.overrides}


# ------------------------------------------------------------------ perfis de permissão
PROTECTED_SUPER_KEYS = {'menu:usuarios', 'level:superadmin', 'action:GET:/admin/permission-profiles',
                        'action:PUT:/admin/permission-profiles/{pid}', 'action:GET:/admin/users',
                        'action:GET:/admin/users/{uid}/permissions', 'action:PUT:/admin/users/{uid}/permissions'}


class ProfileIn(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    description: str = Field(default='', max_length=300)
    overrides: dict[str, StrictBool] = Field(default_factory=dict, max_length=250)
    version: int | None = None


def _check_profile_overrides(overrides: dict, role_code: str | None) -> dict:
    catalog = {entry['key'] for entry in permission_catalog()}
    if overrides.keys() - catalog:
        raise unprocessable('invalid_permission', 'Uma ou mais permissões são desconhecidas.')
    if role_code == 'superadmin' and any(overrides.get(k) is False for k in PROTECTED_SUPER_KEYS):
        raise unprocessable('locked_permission', 'O perfil de superadministrador precisa manter acesso a Usuários e permissões.')
    return {k: v for k, v in overrides.items() if v is False}


@router.get('/permission-profiles')
def list_profiles(p: Principal = Depends(SUPER)):
    with tx() as conn:
        rows = all_(conn, '''select pr.*, (select count(*) from user_permissions up where up.profile_id=pr.id)::int users
                             from permission_profiles pr order by pr.role_code nulls last, pr.name''')
    return {'profiles': jsonable(rows), 'catalog': permission_catalog()}


@router.post('/permission-profiles', status_code=201)
def create_profile(body: ProfileIn, p: Principal = Depends(SUPER)):
    overrides = _check_profile_overrides(body.overrides, None)
    with tx(p.user_id) as conn:
        if one(conn, 'select 1 from permission_profiles where lower(name)=lower(%s)', (body.name.strip(),)):
            raise conflict('name_taken', 'Já existe um perfil com este nome.')
        row = insert(conn, 'permission_profiles', {'name': body.name.strip(), 'description': body.description.strip(),
                                                   'overrides': Jsonb(overrides), 'created_by': p.user_id})
    return jsonable(row)


@router.put('/permission-profiles/{pid}')
def update_profile(pid: uuid.UUID, body: ProfileIn, p: Principal = Depends(SUPER)):
    with tx(p.user_id) as conn:
        current = one(conn, 'select * from permission_profiles where id=%s for update', (pid,))
        if not current:
            raise not_found()
        if body.version is not None and body.version != current['version']:
            raise conflict('profile_changed', 'O perfil foi alterado por outra pessoa. Reabra para atualizar.')
        overrides = _check_profile_overrides(body.overrides, current['role_code'])
        if one(conn, 'select 1 from permission_profiles where lower(name)=lower(%s) and id<>%s', (body.name.strip(), pid)):
            raise conflict('name_taken', 'Já existe um perfil com este nome.')
        row = one(conn, '''update permission_profiles set name=%s, description=%s, overrides=%s, version=version+1
                           where id=%s returning *''',
                  (body.name.strip() if not current['role_code'] else current['name'], body.description.strip(), Jsonb(overrides), pid))
        audit_event(conn, 'permission_profile.changed', 'permission_profiles', pid,
                    details={'previous': current['overrides'], 'current': overrides})
    return jsonable(row)


@router.delete('/permission-profiles/{pid}')
def delete_profile(pid: uuid.UUID, body: DeleteIn, p: Principal = Depends(SUPER)):
    with tx(p.user_id) as conn:
        current = one(conn, 'select * from permission_profiles where id=%s for update', (pid,))
        if not current:
            raise not_found()
        if current['role_code']:
            raise conflict('system_profile', 'Perfis padrão dos papéis não podem ser excluídos.')
        conn.execute('update user_permissions set profile_id=null, version=version+1 where profile_id=%s', (pid,))
        conn.execute('delete from permission_profiles where id=%s', (pid,))
        audit_event(conn, 'permission_profile.deleted', 'permission_profiles', pid, reason=body.reason)
    return {'ok': True}


@router.post('/users/{uid}/roles')
def set_role(uid: uuid.UUID, body: RoleIn, p: Principal = Depends(SUPER)):
    if body.role not in ('client', 'operator', 'admin', 'superadmin', 'owner'):
        raise unprocessable('validation_error', 'Papel inválido.')
    with tx() as conn:
        conn.execute('select pg_advisory_xact_lock(%s)', (8162026,))
        if not one(conn, 'select id from users where id=%s and deleted_at is null for update', (uid,)):
            raise not_found()
        role = one(conn, 'select id from roles where code=%s', (body.role,))
        if body.grant:
            existing = {row['code'] for row in all_(conn, '''
                select r.code from role_assignments a join roles r on r.id=a.role_id
                where a.user_id=%s and a.revoked_at is null''', (uid,))}
            staff = {'operator', 'admin', 'superadmin'}
            if (body.role == 'owner' and existing & staff) or (body.role in staff and 'owner' in existing):
                raise conflict('incompatible_roles', 'O papel de proprietário não pode ser acumulado com um papel de equipe.')
            conn.execute('insert into role_assignments(user_id, role_id, granted_by) values (%s,%s,%s) on conflict do nothing', (uid, role['id'], p.user_id))
        else:
            if str(uid) == p.user_id and body.role == 'superadmin':
                raise bad_request('self', 'Você não pode remover o próprio papel de superadministrador.')
            conn.execute('update role_assignments set revoked_at=%s, revoked_by=%s where user_id=%s and role_id=%s and revoked_at is null',
                         (timeutil.now(), p.user_id, uid, role['id']))
        conn.execute("update auth_sessions set mfa_verified_at=null where user_id=%s", (uid,))
    return {'ok': True}


# ================================================================== relatórios
def _check_range(date_from: datetime, date_to: datetime) -> None:
    if date_from > date_to:
        raise bad_request('invalid_range', 'A data inicial não pode ser maior que a data final.')


def _report_payment_scope(alias: str, view: str) -> str:
    if view == 'unpaid':
        return 'false'
    real = f"""({alias}.provider='mercadopago' and coalesce({alias}.provider_environment='live', false)
        and {alias}.created_at >= coalesce((select (value #>> '{{}}')::timestamptz from global_settings
            where key='payments_real_since'), 'infinity'::timestamptz))"""
    return real if view == 'real' else f'not {real}'


def _report_reservation_scope(alias: str, view: str, *, session: bool = False) -> str:
    reservation_id = f'{alias}.reservation_id' if session else f'{alias}.id'
    if view == 'unpaid':
        return f'not exists (select 1 from payments pm where pm.reservation_id={reservation_id})'
    return f'exists (select 1 from payments pm where pm.reservation_id={reservation_id} and {_report_payment_scope("pm", view)})'


@router.get('/reports/summary')
def report_summary(date_from: datetime, date_to: datetime, view: Literal['real', 'test', 'unpaid'] = 'real', p: Principal = Depends(ADMIN)):
    _check_range(date_from, date_to)
    with tx() as conn:
        scope = _report_payment_scope('pm', view)
        reservation_scope = _report_reservation_scope('s', view, session=True)
        rev_game = all_(conn, f'''select g.title, count(*) payments, sum(pm.amount_cents) revenue_cents from payments pm
                                 join reservations r on r.id=pm.reservation_id join games g on g.id=r.game_id
                                 where {scope} and pm.status='approved' and pm.approved_at between %s and %s group by g.title order by 3 desc''', (date_from, date_to))
        rev_console = all_(conn, f'''select c.name, count(*) payments, sum(pm.amount_cents) revenue_cents, sum(r.minutes) minutes_sold from payments pm
                                    join reservations r on r.id=pm.reservation_id join consoles c on c.id=r.console_id
                                    where {scope} and pm.status='approved' and pm.approved_at between %s and %s group by c.name order by 3 desc''', (date_from, date_to))
        tot = one(conn, f'''select coalesce(sum(amount_cents) filter (where status in ('approved','refunded')),0) gross_cents,
                                  count(*) filter (where status='charged_back') chargebacks
                           from payments pm where {scope} and created_at between %s and %s''', (date_from, date_to))
        ref = one(conn, f"select coalesce(sum(rf.amount_cents),0) c from refunds rf join payments pm on pm.id=rf.payment_id where {scope} and rf.status='completed' and rf.completed_at between %s and %s", (date_from, date_to))
        used = one(conn, f'''select coalesce(sum(s.seconds_used),0)/60 minutes_played, count(*) sessions,
                                   count(*) filter (where s.end_reason='no_show') no_shows from game_sessions s
                                   where s.contract_starts_at between %s and %s and {reservation_scope}''', (date_from, date_to))
        tz = timeutil.TZ.key
        daily = all_(conn, f'''with days as (
                select generate_series((%s::timestamptz at time zone '{tz}')::date, (%s::timestamptz at time zone '{tz}')::date, interval '1 day')::date d)
              select days.d as "day",
                coalesce((select sum(amount_cents) from payments pm where {scope} and status in ('approved','refunded')
                          and (created_at at time zone '{tz}')::date = days.d), 0)::bigint gross_cents,
                coalesce((select sum(rf.amount_cents) from refunds rf join payments pm on pm.id=rf.payment_id where {scope} and rf.status='completed'
                          and (rf.completed_at at time zone '{tz}')::date = days.d), 0)::bigint refunds_cents
              from days order by days.d limit 400''', (date_from, date_to))
        by_status = all_(conn, f'''select status, count(*)::int count, coalesce(sum(amount_cents),0)::bigint amount_cents
                                  from payments pm where {scope} and created_at between %s and %s group by status order by 2 desc''', (date_from, date_to))
        by_provider = all_(conn, f'''select provider, count(*)::int count, coalesce(sum(amount_cents),0)::bigint amount_cents
                                    from payments pm where {scope} and status='approved' and approved_at between %s and %s group by provider order by 3 desc''',
                           (date_from, date_to))
    return {'revenue_by_game': jsonable(rev_game), 'revenue_by_console': jsonable(rev_console),
            'daily': jsonable(daily), 'payments_by_status': jsonable(by_status), 'revenue_by_provider': jsonable(by_provider),
            'gross_cents': tot['gross_cents'], 'refunds_cents': ref['c'], 'net_cents': tot['gross_cents'] - ref['c'],
            'chargebacks': tot['chargebacks'], **jsonable(used)}


@router.get('/reports/export.csv')
def export_csv(kind: str, date_from: datetime, date_to: datetime, view: Literal['real', 'test', 'unpaid'] = 'real', p: Principal = Depends(ADMIN)):
    _check_range(date_from, date_to)
    scope = _report_payment_scope('pm', view)
    reservation_scope = _report_reservation_scope('r', view)
    session_scope = _report_reservation_scope('s', view, session=True)
    queries = {
        'payments': f'''select pm.created_at, pm.approved_at, pm.status, pm.method, pm.provider, pm.amount_cents, r.code reserva, u.username
                       from payments pm join reservations r on r.id=pm.reservation_id join users u on u.id=pm.user_id
                       where {scope} and pm.created_at between %s and %s order by pm.created_at''',
        'reservations': f'''select r.code, r.status, r.mode, r.starts_at, r.ends_at, r.minutes, r.total_cents, g.title jogo, c.name console, u.username
                           from reservations r join games g on g.id=r.game_id join consoles c on c.id=r.console_id join users u on u.id=r.user_id
                           where r.created_at between %s and %s and {reservation_scope} order by r.starts_at''',
        'sessions': f'''select s.contract_starts_at, s.contract_ends_at, s.first_connected_at, s.ended_at, s.end_reason, s.seconds_used,
                              s.input_device, c.name console, u.username
                       from game_sessions s join consoles c on c.id=s.console_id join users u on u.id=s.user_id
                       where s.contract_starts_at between %s and %s and {session_scope} order by s.contract_starts_at''',
        'refunds': f'''select rf.created_at, rf.completed_at, rf.status, rf.amount_cents, rf.reason, r.code reserva from refunds rf
                      join reservations r on r.id=rf.reservation_id join payments pm on pm.id=rf.payment_id
                      where {scope} and rf.created_at between %s and %s order by rf.created_at''',
    }
    if kind not in queries:
        raise bad_request('invalid_kind', 'Tipo de exportação inválido.')
    with tx() as conn:
        rows = all_(conn, queries[kind], (date_from, date_to))
        audit_event(conn, 'report.exported', None, None, details={'kind': kind})
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=';')
    if rows:
        w.writerow(rows[0].keys())
        for r in rows:
            # Neutraliza injeção de fórmulas em planilhas
            w.writerow([("'" + str(v)) if isinstance(v, str) and v[:1] in '=+-@' else v for v in jsonable(r).values()])
    return StreamingResponse(iter(['﻿' + buf.getvalue()]), media_type='text/csv; charset=utf-8',
                             headers={'Content-Disposition': f'attachment; filename="timedefora-{kind}.csv"'})


# ================================================================== notificações
@router.get('/notification-templates')
def templates(p: Principal = Depends(ADMIN)):
    with tx() as conn:
        return jsonable(all_(conn, 'select * from notification_templates order by code, channel'))


class TemplateIn(BaseModel):
    subject: str = Field(max_length=200)
    body_text: str = Field(max_length=10000)
    body_html: str = Field(default='', max_length=20000)
    active: bool = True


@router.put('/notification-templates/{tid}')
def put_template(tid: uuid.UUID, body: TemplateIn, p: Principal = Depends(ADMIN)):
    with tx() as conn:
        conn.execute('update notification_templates set subject=%s, body_text=%s, body_html=%s, active=%s, version=version+1, updated_by=%s where id=%s',
                     (body.subject, body.body_text, body.body_html, body.active, p.user_id, tid))
    return {'ok': True}


@router.get('/notification-deliveries')
def deliveries(status: str | None = None, p: Principal = Depends(ADMIN)):
    with tx() as conn:
        return jsonable(all_(conn, '''select id, channel, event_code, to_address, status, attempts, last_error, sent_at, created_at
                                      from notification_deliveries''' + (' where status=%s' if status else '') + ' order by created_at desc limit 200',
                             [status] if status else []))


@router.post('/notification-deliveries/{did}/retry')
def retry_delivery(did: uuid.UUID, p: Principal = Depends(ADMIN)):
    with tx() as conn:
        conn.execute("update notification_deliveries set status='pending', next_attempt_at=%s, attempts=least(attempts, max_attempts-1) where id=%s",
                     (timeutil.now(), did))
    return notifications.process_deliveries(only_id=str(did))


# ================================================================== auditoria, suporte, LGPD, configurações
@router.get('/audit')
def audit(table_name: str | None = None, record_id: str | None = None, actor: uuid.UUID | None = None,
          source: str | None = None, action: str | None = None, date_from: datetime | None = None, date_to: datetime | None = None,
          limit: int = Query(200, ge=1, le=1000), p: Principal = Depends(ADMIN),
          paged: bool = False, page_size: int = PageSize, offset: int = Offset):
    q = 'select a.*, u.username actor_username from audit_logs a left join users u on u.id=a.actor_user_id where true'
    params: list = []
    if table_name: q += ' and a.table_name=%s'; params.append(table_name)
    if record_id: q += ' and a.record_id=%s'; params.append(record_id)
    if actor: q += ' and a.actor_user_id=%s'; params.append(actor)
    if source: q += ' and a.source=%s'; params.append(source)
    if action: q += ' and strpos(lower(a.action), lower(%s)) > 0'; params.append(action)
    if date_from: q += ' and a.occurred_at >= %s'; params.append(date_from)
    if date_to: q += ' and a.occurred_at < %s'; params.append(date_to)
    if not p.has('superadmin'):
        q += " and coalesce(a.table_name,'') not in ('auth_sessions','mfa_factors','mfa_recovery_codes','password_reset_tokens','email_verification_codes','oauth_states')"
    with tx() as conn:
        fix = (lambda rows: rows) if _money_visible(p) else (lambda rows: [scrub_audit_row(r) for r in rows])
        return _paged(conn, q, params, 'a.id desc', paged, page_size, offset, limit, fix)


@router.get('/support/tickets')
def support_tickets(status: str | None = None, q: str = '', p: Principal = Depends(OPERATOR),
                    paged: bool = False, page_size: int = PageSize, offset: int = Offset,
                    date_from: date | None = None, date_to: date | None = None):
    query = q.strip()
    days, day_params = _day_range('t.updated_at', date_from, date_to)
    with tx() as conn:
        return _paged(conn, '''select t.*, u.username from support_tickets t join users u on u.id=t.user_id
                                      where (%s = '' or t.status = %s)
                                        and (%s = '' or strpos(lower(t.subject), lower(%s)) > 0
                                             or strpos(lower(u.username), lower(%s)) > 0 or t.id::text = %s)''' + days,
                      [status or '', status or '', query, query, query, query, *day_params],
                      't.updated_at desc, t.id', paged, page_size, offset, 200,
                      (lambda rows: rows) if _money_visible(p) else scrub_support_money)


@router.get('/support/tickets/{tid}')
def support_ticket_for_audit(tid: uuid.UUID, p: Principal = Depends(OPERATOR)):
    with tx() as conn:
        t = one(conn, 'select * from support_tickets where id=%s', (tid,))
        if not t:
            raise not_found('Chamado não encontrado.')
        client = one(conn, 'select full_name, username, email, status, created_at from users where id=%s', (t['user_id'],))
        from ..core.permissions import is_allowed, route_menu, action_key
        def may_read(path: str, level: str) -> bool:
            return p.has(level) and is_allowed(p.permissions, f'level:{level}',
                None if p.has('superadmin') else route_menu(path), action_key('GET', path))
        if client and not (p.has('admin') and may_read('/admin/users', 'operator')):
            client['email'] = client['email'][:2] + '***@' + client['email'].split('@')[-1]
            client['full_name'] = client['full_name'].split(' ')[0]
        uid = t['user_id']
        may_see_amounts = _money_visible(p) and may_read('/admin/payments', 'admin')
        result = {**jsonable(t), 'client': jsonable(client), 'messages': jsonable(support.ticket_messages(conn, tid)),
                  'attachments': jsonable(support.ticket_attachments(conn, tid, staff=True))}
        if may_read('/admin/reservations', 'operator'):
            amount = ', r.total_cents' if may_see_amounts else ''
            result['reservations'] = jsonable(all_(conn, f'''select r.code, r.status, r.starts_at, r.ends_at,
                                                                   g.title game_title, c.name console_name{amount}
                                                            from reservations r left join games g on g.id=r.game_id
                                                            left join consoles c on c.id=r.console_id
                                                            where r.user_id=%s order by r.created_at desc, r.id desc limit 10''', (uid,)))
        if may_read('/admin/sessions', 'operator'):
            result['sessions'] = jsonable(all_(conn, '''select s.status, s.contract_starts_at, s.contract_ends_at, s.ended_at,
                                                               g.title game_title, c.name console_name
                                                        from game_sessions s left join reservations r on r.id=s.reservation_id
                                                        left join games g on g.id=r.game_id left join consoles c on c.id=s.console_id
                                                        where s.user_id=%s order by s.created_at desc, s.id desc limit 10''', (uid,)))
        if may_see_amounts:
            result['payments'] = jsonable(all_(conn, '''select status, amount_cents, currency, created_at from payments
                                                       where user_id=%s order by created_at desc, id desc limit 10''', (uid,)))
        if not _money_visible(p):
            catalog = {key: [(row['game_title'], row['console_name']) for row in result.get(key, [])]
                       for key in ('reservations', 'sessions')}
            result = scrub_support_money(result)
            # nomes de jogo e console são de catálogo ("PS5 11.00" não é valor): só o "R$" sai, como na tela de reservas
            for key, names in catalog.items():
                for row, (game, console) in zip(result.get(key, []), names):
                    row.update(scrub_money({'game_title': game, 'console_name': console}))
        return result


@router.post('/support/tickets/{tid}/messages', status_code=201)
def reply_to_support_ticket(tid: uuid.UUID, body: SupportMessageIn, p: Principal = Depends(OPERATOR)):
    with tx() as conn:
        t = one(conn, 'select * from support_tickets where id=%s for update', (tid,))
        if not t:
            raise not_found('Chamado não encontrado.')
        result = jsonable(support.reply(conn, t, p.user_id, body.body, is_staff=True))
        return result if _money_visible(p) else scrub_support_money(result)


@router.patch('/support/tickets/{tid}')
def patch_ticket(tid: uuid.UUID, body: dict, p: Principal = Depends(OPERATOR)):
    with tx() as conn:
        try:
            row = _patch(conn, 'support_tickets', tid, body, {'status', 'priority', 'assigned_to'})
            if 'status' in body:
                closed_at = timeutil.now() if body['status'] == 'closed' else None
                row = update(conn, 'support_tickets', tid, {'closed_at': closed_at})
            result = jsonable(row)
            return result if _money_visible(p) else scrub_support_money(result)
        except psycopg.errors.CheckViolation:
            raise unprocessable('validation_error', 'Status ou prioridade inválidos.')


@router.post('/support/tickets/{tid}/ai-draft', status_code=201)
def support_ai_draft(tid: uuid.UUID, p: Principal = Depends(OPERATOR)):
    """MEL-0086 fase 3: rascunho de resposta; a equipe revisa e envia (nada sai sozinho)."""
    from ..services import ai_assist
    result = jsonable(ai_assist.run_draft_ticket(tid, p.user_id))
    return result if _money_visible(p) else scrub_support_money(result)


@router.post('/owner-reviews/{cid}/ai-review', status_code=201)
def owner_review_ai(cid: uuid.UUID, p: Principal = Depends(SUPER)):
    """MEL-0086 fase 4: pré-análise do console; quem aprova continua sendo o superadmin."""
    from ..services import ai_assist
    return _scrub(p, jsonable(ai_assist.run_review_console(cid, p.user_id)))


@router.get('/support/ai-conversations')
def support_ai_conversations(p: Principal = Depends(ADMIN)):
    from ..services import ai_assist
    with tx() as conn:
        audit_event(conn, 'ai.history_viewed')
        return jsonable(ai_assist.conversations(conn))


@router.get('/support/ai-conversations/{cid}')
def support_ai_conversation(cid: uuid.UUID, p: Principal = Depends(ADMIN)):
    from ..services import ai_assist
    with tx() as conn:
        audit_event(conn, 'ai.conversation_viewed', 'ai_conversations', cid)
        return jsonable(ai_assist.conversation_messages(conn, cid))


@router.get('/feedback')
def feedback_report(rating: float | None = Query(default=None, ge=1, le=5), with_comment: bool = False,
                    p: Principal = Depends(OPERATOR)):
    with tx() as conn:
        return jsonable(session_feedback.report(conn, rating, with_comment))


class ModerateFeedbackIn(BaseModel):
    hidden: bool
    reason: str = Field(default='', max_length=500)


@router.patch('/feedback/{fid}')
def moderate_feedback(fid: uuid.UUID, body: ModerateFeedbackIn, p: Principal = Depends(OPERATOR)):
    with tx(p.user_id) as conn:
        return jsonable(session_feedback.moderate(conn, fid, body.hidden, p.user_id, body.reason))


@router.get('/data-requests')
def data_requests(p: Principal = Depends(ADMIN)):
    with tx() as conn:
        return jsonable(all_(conn, '''select d.*, u.username from data_subject_requests d join users u on u.id=d.user_id
                                      order by (d.status in ('open','in_progress')) desc, d.created_at desc'''))


class DataResolveIn(BaseModel):
    status: str
    resolution: str = Field(min_length=3, max_length=2000)


@router.post('/data-requests/{did}/resolve')
def resolve_data(did: uuid.UUID, body: DataResolveIn, p: Principal = Depends(ADMIN)):
    if body.status not in ('in_progress', 'completed', 'rejected'):
        raise unprocessable('validation_error', 'Status inválido.')
    from ..services.account_deletion import resolve_request
    return resolve_request(did, body.status, body.resolution, p.user_id)


CRITICAL_SETTINGS = {'ps5_disconnect_ai_enabled', 'console_error_guard_enabled', 'sales_paused', 'cancel_full_refund_min_minutes_before', 'cancel_late_retention_pct', 'hold_minutes', 'owner_share_bps', 'screen_guard_enabled',
                     'owner_terms_v21_enabled', 'owner_terms_v21_starts_at', 'owner_terms_v21_notice_at', 'payout_provider',
                     'psapp_link_enabled', 'payout_delay_days', 'payment_gateway', 'stripe_required_to_publish', 'stripe_payout_weekday', 'stripe_payout_hour', 'streamer_retained_expiry_days', 'streamer_retained_expiry_test', 'streamer_terms_notice_days', 'streamer_pix_mfa_cooldown_hours', 'streamer_applications_enabled', 'streamer_partnership_notices_enabled', 'streamer_exit_request_enabled', 'streamer_confirmation_daily_limit', 'streamer_digest_hour', 'payments_live', 'payments_real_since', 'spectator_mode_enabled', 'spectator_console_ids', 'spectator_max_per_console',
                     'spectator_requires_screen_guard', 'checkout_connection_consent_enabled', 'checkout_connection_policy_version'}

STREAMER_REVIEW_SETTINGS = {'streamer_review_days', 'streamer_review_external_days',
                            'streamer_review_day_type', 'streamer_review_external_day_type',
                            'streamer_review_holidays', 'streamer_review_auto_release_enabled'}
CRITICAL_SETTINGS |= STREAMER_REVIEW_SETTINGS


@router.get('/settings/payment-account')
def payment_account(p: Principal = Depends(ADMIN)):
    # Somente os campos explicitamente necessários saem do servidor.
    account = None
    with tx() as conn:
        try:
            mp_config = payment_config.get_effective_mp_config(conn)
        except payment_config.PaymentConfigError as exc:
            raise AppError(503, 'payment_config_unavailable', str(exc)) from None
        row = one(conn, 'select updated_at from payment_provider_config where id=1')
        values = get_settings(conn)
        last = one(conn, "select max(received_at) as received_at from webhook_events where provider = 'mercadopago'")
    if mp_config.access_token:
        try:
            response = httpx.get('https://api.mercadopago.com/users/me',
                                 headers={'Authorization': f'Bearer {mp_config.access_token}'},
                                 timeout=5, follow_redirects=False)
            if response.status_code == 200:
                data = response.json()
                if isinstance(data, dict):
                    nickname = data.get('nickname')
                    email = data.get('email')
                    account = {'nickname': nickname[:100] if isinstance(nickname, str) else None,
                               'email_masked': _mask_payment_email(email)}
        except (httpx.HTTPError, ValueError):
            pass
    has_screen_config = mp_config.token_source == 'tela' or mp_config.webhook_source == 'tela'
    return jsonable({'account': account, 'provider': 'mercadopago' if values.get('payments_live') is True else 'simulated',
                     'environment': mp_config.environment if mp_config.environment in ('test', 'live') else None,
                     'token_configured': bool(mp_config.access_token),
                     'webhook_secret_configured': bool(mp_config.webhook_secret),
                     'token_source': mp_config.token_source, 'webhook_source': mp_config.webhook_source,
                     'master_key_configured': payment_config.master_key_configured(),
                     'updated_at': row.get('updated_at') if (row and has_screen_config) else None,
                     'webhook_url': settings.api_public_url.rstrip('/') + '/webhooks/mercadopago',
                     'last_webhook': last['received_at'] if last else None,
                     'payments_live': values.get('payments_live') is True})


def _require_credentials_owner(p: Principal) -> None:
    if not p.has('superadmin') or not is_allowed(p.permissions, 'level:superadmin') or not p.mfa_enabled or not p.mfa_verified:
        raise forbidden('Somente superadministrador com MFA confirmado pode alterar credenciais.')


def _payment_pendencies(conn) -> dict:
    """Card 480: o que ficaria preso na conta/ambiente atual do Mercado Pago depois de uma troca."""
    rows = all_(conn, """
        select 'payment' kind, r.code reservation_code, p.amount_cents, p.status, p.created_at
          from payments p join reservations r on r.id=p.reservation_id
         where p.provider='mercadopago' and p.status in ('created','pending')
        union all
        select 'refund', r.code, rf.amount_cents, rf.status, rf.created_at
          from refunds rf join payments p on p.id=rf.payment_id join reservations r on r.id=p.reservation_id
         where p.provider='mercadopago' and rf.status in ('requested','processing')
         order by 5 desc""")
    return {'pending_payments': sum(r['kind'] == 'payment' for r in rows),
            'open_refunds': sum(r['kind'] == 'refund' for r in rows),
            'items': rows[:20]}


@router.get('/settings/payment-account/pendencies')
def payment_account_pendencies(p: Principal = Depends(ADMIN)):
    _require_credentials_owner(p)
    with tx() as conn:
        return _scrub(p, jsonable(_payment_pendencies(conn)))


class PaymentCredentialsIn(BaseModel):
    model_config = ConfigDict(extra='ignore')
    environment: Literal['test', 'live']
    access_token: SecretStr
    webhook_secret: SecretStr | None = None
    totp_code: SecretStr
    reason: str = Field(min_length=5, max_length=500)
    confirm_pending: bool = False


@router.put('/settings/payment-account')
def update_payment_account(body: PaymentCredentialsIn, p: Principal = Depends(ADMIN)):
    _require_credentials_owner(p)
    reason = body.reason.strip()
    token = body.access_token.get_secret_value().strip()
    webhook = body.webhook_secret.get_secret_value().strip() if body.webhook_secret is not None else None
    code = body.totp_code.get_secret_value().strip()
    if (len(reason) < 5 or not token or len(token) > 1000 or any(ch.isspace() for ch in token)
            or (webhook is not None and (not webhook or len(webhook) > 1000))):
        raise unprocessable('validation_error', 'Confira as credenciais e informe um motivo com pelo menos 5 caracteres.')
    if any(secret and secret in reason for secret in (token, webhook, code)):
        raise unprocessable('validation_error', 'O motivo não deve conter credenciais ou código de autenticação.')
    if not payment_config.master_key_configured():
        raise AppError(503, 'payment_master_key_missing', 'Configure a chave mestra de pagamentos no servidor.')
    if not body.confirm_pending:   # antes do 2FA, para não gastar o código
        with tx() as conn:
            pending = _payment_pendencies(conn)
        if pending['items']:
            raise conflict('payment_pending_confirmation_required',
                           'Há pagamentos ou estornos pendentes na conta atual. Confira a lista e confirme a troca.')
    with auth_service._mfa_attempt(p.user_id, 'payment_credentials') as conn:
        factor = one(conn, 'select * from mfa_factors where user_id=%s and confirmed_at is not null and disabled_at is null for update', (p.user_id,))
        if not factor or not auth_service._check_totp(conn, factor, code):
            raise bad_request('invalid_code', 'Código inválido.')
    try:
        response = httpx.get('https://api.mercadopago.com/users/me', headers={'Authorization': f'Bearer {token}'}, timeout=5, follow_redirects=False)
        data = response.json() if response.status_code == 200 else None
        tags = data.get('tags') if isinstance(data, dict) else None
        if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
            raise ValueError
    except (httpx.HTTPError, ValueError):
        raise AppError(422, 'mp_token_invalid', 'Não foi possível validar a credencial no Mercado Pago.') from None
    is_test = 'test_user' in tags or token.startswith('TEST-')
    if (body.environment == 'test') != is_test:
        raise unprocessable('mp_environment_mismatch', 'A conta não corresponde ao ambiente informado.')
    with tx(p.user_id) as conn:
        maintenance.lock(conn)
        try:
            before = payment_config.get_effective_mp_config(conn)
            before_env = before.environment
            before_secrets = (before.access_token, before.webhook_secret)
        except payment_config.PaymentConfigError:
            row = one(conn, 'select mp_env from payment_provider_config where id=1')
            before_env = (row['mp_env'] if row else None) or settings.mp_env
            before_secrets = ()
        if any(secret and secret in reason for secret in before_secrets):
            raise unprocessable('validation_error', 'O motivo não deve conter credenciais.')
        with without_settings_snapshot():
            live = get_settings(conn).get('payments_live') is True
        if live and body.environment != 'live':
            raise conflict('payments_live_enabled', 'Desligue os pagamentos reais antes de selecionar teste.')
        try:
            payment_config.store_credentials(conn, environment=body.environment, access_token=token, webhook_secret=webhook, updated_by=p.user_id)
        except payment_config.PaymentConfigError as exc:
            raise AppError(503, 'payment_config_unavailable', str(exc)) from None
        audit_event(conn, 'payment.credentials_updated', 'payment_provider_config', '1', reason=reason,
                    details={'token_changed': True, 'webhook_secret_changed': webhook is not None,
                             'env_before': before_env, 'env_after': body.environment, 'source': 'tela'})
    return {'ok': True}


def _mask_payment_email(email):
    if not isinstance(email, str) or email.count('@') != 1:
        return None
    local, domain = email.split('@')
    if not local or not domain or len(email) > 254:
        return None
    return local[0] + '•••@•••'


@router.get('/settings')
def get_all_settings(p: Principal = Depends(ADMIN)):
    from ..services.spectator_authority import metrics as spectator_metrics
    with tx() as conn:
        current = get_settings(conn)
        unlinked = psapp_flow.unlinked_ps5_count(conn)
        doomed = psapp_flow.unlinked_ps5_reservations(conn)
        spectator = spectator_metrics(conn)
        streamer_quota = streamer_applications.confirmations(conn)
    hidden = set() if _money_visible(p) else set(MONEY_SETTINGS)  # só as chaves: mascarar texto seria gravado de volta
    if not p.has('superadmin'):
        hidden.update(('multiplayer_enabled', 'multiplayer_test_users'))
        hidden.update(STREAMER_REVIEW_SETTINGS)
    return {'values': {k: v for k, v in current.items() if k not in hidden},
            'defaults': {k: v for k, v in DEFAULTS.items() if k not in hidden}, 'critical': sorted(CRITICAL_SETTINGS - hidden),
            'spectator': spectator, 'psapp_unlinked_ps5': unlinked,
            'psapp_unlinked_reservations': doomed,
            'supplier_readiness': legal.supplier_readiness(current),
            # Card 601: o próprio pedido do painel mostra se o site assina o IP com o segredo certo.
            'streamer_readiness': {'ready': client_signed_var.get(), **streamer_quota},
            # Card 597: só o estado; a chave e os segredos nunca saem do servidor.
            'stripe': {'configured': stripe_provider.configured(), 'test_users': len(settings.stripe_test_user_ids)}}


@router.get('/settings/stripe-status')
def stripe_status(p: Principal = Depends(ADMIN)):
    """Card 597: o que está configurado para o Stripe de teste. Só sim/não, nomes da lista e id mascarado."""
    with tx() as conn:
        users = all_(conn, 'select username from users where id::text = any(%s) order by username',
                     (list(settings.stripe_test_user_ids),))
    return {'secret_key': bool(stripe_provider.secret_key()),
            'webhook_secret': settings.stripe_webhook_secret.startswith('whsec_'),
            'test_users': [u['username'] for u in users],
            **stripe_provider.webhook_endpoint()}


class SettingIn(BaseModel):
    value: object
    reason: str = Field(default='', max_length=500)


@router.put('/settings/{key}')
@without_settings_snapshot()
def put_setting(key: str, body: SettingIn, p: Principal = Depends(ADMIN)):
    if key not in DEFAULTS:
        raise not_found('Configuração desconhecida.')
    if key in MONEY_SETTINGS:
        _require_money(p)
    if key in ('multiplayer_enabled', 'multiplayer_test_users'):
        if not p.has('superadmin') or not is_allowed(p.permissions, 'level:superadmin') or not p.mfa_enabled or not p.mfa_verified:
            raise forbidden('Somente superadministrador com MFA confirmado pode alterar esta configuração.')
        if len(body.reason.strip()) < 5:
            raise unprocessable('validation_error', 'Informe um motivo com pelo menos 5 caracteres.')
        if key == 'multiplayer_test_users':
            if not isinstance(body.value, list) or len(body.value) > 2 or any(not isinstance(v, str) for v in body.value):
                raise unprocessable('validation_error', 'Informe até dois usuários.')
            try:
                body.value = [str(uuid.UUID(v)) for v in body.value]
            except ValueError:
                raise unprocessable('validation_error', 'Identificador de usuário inválido.') from None
            if len(set(body.value)) != len(body.value):
                raise unprocessable('validation_error', 'Informe usuários diferentes.')
    if key in ('payments_real_since', 'streamer_retained_expiry_since'):
        raise forbidden('A data de corte é definida automaticamente.')
    if key == 'streamer_review_auto_release_enabled':
        if not p.has('superadmin') or not is_allowed(p.permissions, 'level:superadmin') or not p.mfa_enabled or not p.mfa_verified:
            raise forbidden('Somente superadministrador com MFA recente pode alterar esta configuração.')
    if key in ('payments_live', 'stripe_required_to_publish'):
        if not p.has('superadmin') or not is_allowed(p.permissions, 'level:superadmin') or not p.mfa_enabled or not p.mfa_verified:
            raise forbidden('Somente superadministrador com MFA confirmado pode alterar esta configuração.')
        if len(body.reason.strip()) < 5:
            raise unprocessable('validation_error', 'Informe um motivo com pelo menos 5 caracteres.')
    if key in CRITICAL_SETTINGS - {'sales_paused'} and not p.has('superadmin'):
        raise forbidden('Somente superadministradores alteram esta configuração.')
    if key in STREAMER_REVIEW_SETTINGS:
        if len(body.reason.strip()) < 5:
            raise unprocessable('validation_error', 'Informe um motivo com pelo menos 5 caracteres.')
        if key in ('streamer_review_days', 'streamer_review_external_days') and (type(body.value) is not int or not 1 <= body.value <= 365):
            raise unprocessable('validation_error', 'Informe um prazo inteiro de 1 a 365 dias.')
        if key in ('streamer_review_day_type', 'streamer_review_external_day_type') and body.value not in ('business', 'calendar'):
            raise unprocessable('validation_error', 'Tipo de dia inválido.')
        if key == 'streamer_review_holidays':
            if not isinstance(body.value, list) or len(body.value) > 1000:
                raise unprocessable('validation_error', 'Informe uma lista de datas de feriados.')
            try:
                if any(not isinstance(v, str) or date.fromisoformat(v).isoformat() != v for v in body.value):
                    raise ValueError
            except ValueError:
                raise unprocessable('validation_error', 'Informe datas válidas no formato AAAA-MM-DD.') from None
            if len(set(body.value)) != len(body.value):
                raise unprocessable('validation_error', 'Informe datas de feriados sem repetição.')
    default = DEFAULTS[key]
    if key == 'spectator_max_per_console' and (type(body.value) is not int or not 1 <= body.value <= 50):
        raise unprocessable('validation_error', 'Limite de espectadores: use de 1 a 50.')
    if key == 'spectator_console_ids' and (not isinstance(body.value, list) or len(body.value) > 100 or
            any(not isinstance(v, str) or len(v) != 36 for v in body.value)):
        raise unprocessable('validation_error', 'Informe uma lista de UUIDs de consoles.')
    if key == 'spectator_console_ids':
        try:
            body.value = list(dict.fromkeys(str(uuid.UUID(value)) for value in body.value))
        except ValueError:
            raise unprocessable('validation_error', 'UUID de console inválido.') from None
    if key == 'spectator_mode_enabled' and body.value is False:
        from ..services.spectators import registry as spectator_registry
        spectator_registry.stop()
    if isinstance(default, bool) and not isinstance(body.value, bool) or \
       isinstance(default, int) and not isinstance(default, bool) and not isinstance(body.value, int) or \
       isinstance(default, list) and not isinstance(body.value, list) or isinstance(default, str) and not isinstance(body.value, str):
        raise unprocessable('validation_error', 'Tipo de valor inválido para esta configuração.')
    if key in PS5_SCREEN_LIMIT_MAX:
        maximum = PS5_SCREEN_LIMIT_MAX[key]
        if type(body.value) is not int or not 1 <= body.value <= maximum:
            raise unprocessable('validation_error', f'Informe um número inteiro de 1 a {maximum}.')
    if key == 'cancel_late_retention_pct':
        if type(body.value) is not int or not 0 <= body.value <= 100:
            raise unprocessable('validation_error', 'Informe um percentual inteiro de 0 a 100.')
        if len(body.reason.strip()) < 5:
            raise unprocessable('validation_error', 'Informe um motivo com pelo menos 5 caracteres.')
    if key == 'booking_rate_cents_per_minute' and (type(body.value) is not int or not 0 <= body.value <= 49000):
        raise unprocessable('validation_error', 'Informe de 0 a 49000 centavos por minuto.')
    if key == 'payout_delay_days' and len(body.reason.strip()) < 5:
        raise unprocessable('validation_error', 'Informe um motivo com pelo menos 5 caracteres.')
    if key == 'payout_delay_days' and (type(body.value) is not int or not 1 <= body.value <= 30):
        raise unprocessable('validation_error', 'Informe um número inteiro de 1 a 30 dias.')
    if key in ('stripe_payout_weekday', 'stripe_payout_hour'):
        maximum = 6 if key == 'stripe_payout_weekday' else 23
        if type(body.value) is not int or not 0 <= body.value <= maximum:
            raise unprocessable('validation_error', f'Informe um número inteiro de 0 a {maximum}.')
    if key == 'streamer_pix_mfa_cooldown_hours' and (type(body.value) is not int or not 1 <= body.value <= 720):
        raise unprocessable('invalid_value', 'Informe uma carência entre 1 e 720 horas.')
    if key == 'streamer_confirmation_daily_limit' and (type(body.value) is not int or not 1 <= body.value <= 200):
        raise unprocessable('validation_error', 'Informe um número inteiro de 1 a 200 e-mails por dia.')
    if key == 'streamer_digest_hour' and (type(body.value) is not int or not 0 <= body.value <= 23):
        raise unprocessable('validation_error', 'Informe um número inteiro de 0 a 23.')
    if key in ('streamer_partnership_notices_enabled', 'streamer_exit_request_enabled') and type(body.value) is not bool:
        raise unprocessable('validation_error', 'Informe verdadeiro ou falso.')
    if key == 'streamer_applications_enabled' and body.value is True and not client_signed_var.get():
        raise conflict('streamer_not_ready', 'O site não está assinando o IP do visitante. Crie TDF_CLIENT_IP_SECRET '
                                             'com o mesmo valor na API e na Vercel antes de ligar a candidatura.')
    if key == 'streamer_retained_expiry_days' and (type(body.value) is not int or body.value != 0):
        raise unprocessable('validation_error', 'A perda por prazo foi extinta: o valor só pode ser 0.')
    if key == 'streamer_terms_notice_days' and (type(body.value) is not int or not streamer_terms.MIN_NOTICE_DAYS <= body.value <= 90):
        raise unprocessable('validation_error', 'Informe de 30 a 90 dias.')
    if key == 'payment_gateway' and body.value not in ('mercadopago', 'stripe'):
        raise unprocessable('validation_error', 'Provedor de pagamento: mercadopago ou stripe.')
    if key == 'payout_provider':
        from ..services.owner_payouts import PROVIDERS
        if body.value not in PROVIDERS:
            raise unprocessable('validation_error', 'Provedor de repasse desconhecido: ' + ', '.join(PROVIDERS))
        if body.value == 'sandbox' and settings.is_production:
            raise unprocessable('validation_error', 'O provedor sandbox não pode ser usado em produção.')
    if key == 'console_reconnect_timeout_seconds' and (type(body.value) is not int or not 15 <= body.value <= 300):
        raise unprocessable('validation_error', 'Prazo de reconexão: use de 15 a 300 segundos.')
    if key == 'join_bonus_seconds' and not 0 <= body.value <= 300:
        raise unprocessable('validation_error', 'Tempo extra do jogador: use de 0 a 300 segundos.')
    if key == 'game_detect_max_tiles' and not 1 <= body.value <= 15:
        raise unprocessable('validation_error', 'Ícones percorridos para achar o jogo: use de 1 a 15.')
    if key == 'prep_lead_minutes' and not 1 <= body.value <= 60:
        raise unprocessable('validation_error', 'Antecedência da preparação: use de 1 a 60 minutos.')
    if key == 'player_video_max_kbps' and not 1000 <= body.value <= 15000:
        raise unprocessable('validation_error', 'Qualidade do vídeo: use de 1000 a 15000 kbps.')
    if key == 'support_attachment_retention_days' and (type(body.value) is not int or not 1 <= body.value <= 365):
        raise unprocessable('validation_error', 'Prazo para apagar anexos: use de 1 a 365 dias.')
    if key == 'min_download_mbps' and (type(body.value) is not int or not 1 <= body.value <= 1000):
        raise unprocessable('validation_error', 'Download mínimo: use de 1 a 1000 Mbps.')
    if key == 'max_rtt_ms' and (type(body.value) is not int or not 20 <= body.value <= 500):
        raise unprocessable('validation_error', 'Latência máxima: use de 20 a 500 ms.')
    if key == 'max_jitter_ms' and (type(body.value) is not int or not 5 <= body.value <= 200):
        raise unprocessable('validation_error', 'Variação (jitter) máxima: use de 5 a 200 ms.')
    if key == 'max_packet_loss_pct' and (type(body.value) is not int or not 1 <= body.value <= 20):
        raise unprocessable('validation_error', 'Perda máxima de pacotes: use de 1 a 20%.')
    if key == 'instagram_handle':
        body.value = str(body.value).strip().lstrip('@')
        if body.value and not re.match(r'^[A-Za-z0-9._]{1,30}$', body.value):
            raise unprocessable('validation_error', 'Instagram: use só letras, números, ponto e sublinhado (até 30), sem @.')
    if key in ('support_email', 'privacy_email'):
        body.value = str(body.value).strip()
        if err := legal.validate_monitored_email(body.value):
            raise unprocessable('validation_error', err)
    if key == 'company_document':
        body.value = str(body.value).strip()
        if err := legal.validate_company_document(body.value):
            raise unprocessable('validation_error', err)
    if key in ('company_legal_name', 'company_document', 'company_address', 'support_email', 'privacy_email', 'dpo_contact') and len(str(body.value)) > 200:
        raise unprocessable('validation_error', 'Use no máximo 200 caracteres.')
    if key == 'company_legal_name':
        body.value = str(body.value).strip()
        if len(body.value) < 3:
            raise unprocessable('validation_error', 'Informe o nome civil completo ou a razão social.')
    if key == 'company_address':
        body.value = str(body.value).strip()
        if body.value and len(body.value) < 5:
            raise unprocessable('validation_error', 'Informe o endereço completo do fornecedor.')
    if key == 'owner_payout_sla_text':
        body.value = str(body.value).strip()
        if not 5 <= len(body.value) <= 240:
            raise unprocessable('validation_error', 'Informe o prazo operacional de repasse (5 a 240 caracteres).')
    if key == 'checkout_connection_policy_version':
        body.value = str(body.value).strip()
        if not 1 <= len(body.value) <= 60 or not legal.is_connection_policy_version(body.value):
            raise unprocessable('validation_error', 'Informe uma versão específica de requisitos de conexão (prefixo MEL-0015-).')
    if key == 'owner_share_bps':
        if not p.has('superadmin') or not is_allowed(p.permissions, 'level:superadmin'):
            raise forbidden()
        if type(body.value) is not int or not 0 <= body.value <= 10000:
            raise unprocessable('validation_error', 'Parcela do proprietário: use de 0 a 10000 pontos-base.')
    with tx() as conn:
        if key == 'streamer_review_auto_release_enabled':
            session = one(conn, '''select mfa_verified_at from auth_sessions where id=%s and user_id=%s
                and revoked_at is null and expires_at>%s for update''', (p.session_id, p.user_id, timeutil.now()))
            verified = session['mfa_verified_at'] if session else None
            age = timeutil.now() - verified if verified else None
            if age is None or age < timedelta(0) or age > timedelta(minutes=10):
                raise forbidden('Confirme o MFA nos últimos 10 minutos para alterar esta configuração.')
        if key in ('multiplayer_enabled', 'multiplayer_test_users'):
            conn.execute("select pg_advisory_xact_lock(hashtext('mel0049-access'))")
        from ..services import owner_terms
        owner_terms.lock(conn, exclusive=True)
        if key == 'payment_gateway':
            maintenance.lock(conn)   # serializa com o checkout e com a ativação dos pagamentos reais
            if body.value == 'stripe':
                if get_settings(conn).get('payments_live') is True:
                    raise conflict('payments_live_enabled', 'Desligue os pagamentos reais: o Stripe funciona só em teste.')
                if not stripe_provider.configured():
                    raise conflict('stripe_not_configured',
                                   'Configure no servidor a chave de teste e o segredo do webhook do Stripe.')
        if key == 'payments_live':
            maintenance.lock(conn)
            if body.value is True and get_settings(conn).get('payment_gateway') == 'stripe':
                raise conflict('gateway_stripe_test_only', 'Selecione o Mercado Pago: o Stripe funciona só em teste.')
            if body.value is True:
                try:
                    mp_config = payment_config.get_effective_mp_config(conn)
                except payment_config.PaymentConfigError as exc:
                    raise AppError(503, 'payment_config_unavailable', str(exc)) from None
                missing = [label for ok, label in (
                    (mp_config.environment == 'live', 'ambiente Real'), (mp_config.access_token, 'Access Token de produção'),
                    (mp_config.webhook_secret, 'assinatura do webhook de produção')) if not ok]
                if missing:
                    raise conflict('payments_not_ready', 'Para ligar, salve em Pagamentos: ' + ', '.join(missing) + '.')
                active_test = one(conn, """select 1 from reservations r where r.status in ('pending_payment','confirmed','active')
                    and not exists (select 1 from payments pm where pm.reservation_id=r.id and pm.provider='mercadopago'
                      and pm.provider_environment='live' and pm.status='approved' and not pm.is_duplicate
                      and pm.created_at >= coalesce((select (value #>> '{}')::timestamptz from global_settings
                          where key='payments_real_since'), 'infinity'::timestamptz)) limit 1""")
                if active_test:
                    raise conflict('payments_test_open', 'Há reservas de teste em andamento.')
                if not get_settings(conn).get('payments_real_since'):
                    conn.execute('''insert into global_settings(key,value,updated_by) values ('payments_real_since',%s,%s)
                        on conflict (key) do update set value=excluded.value,updated_by=excluded.updated_by''',
                        (Jsonb(timeutil.now().isoformat()), p.user_id))
        owner_terms.validate_setting(conn, key, body.value)
        if key == 'checkout_connection_policy_version':
            doc = one(conn, "select id, version, title, body, requires_legal_review from policy_documents where kind='cancellation' and version=%s", (body.value,))
            if not doc:
                raise unprocessable('validation_error', 'Versão dos requisitos de conexão não encontrada.')
            blockers = legal.policy_activation_blockers(get_settings(conn), doc, require_connection_version=True)
            if blockers:
                raise conflict('policy_not_ready', ' '.join(blockers))
        if key == 'checkout_connection_consent_enabled' and body.value is True:
            st = get_settings(conn)
            target_version = str(st.get('checkout_connection_policy_version') or legal.CONNECTION_POLICY_VERSION).strip()
            doc = one(conn, "select id, version, title, body, requires_legal_review from policy_documents where kind='cancellation' and version=%s", (target_version,))
            if not doc:
                raise conflict('policy_not_ready', 'Versão configurada dos requisitos de conexão não encontrada.')
            blockers = legal.policy_activation_blockers(st, doc, require_connection_version=True)
            if blockers:
                raise conflict('policy_not_ready', ' '.join(blockers))
        if key == 'spectator_console_ids' and body.value:
            consoles = conn.execute('''select c.id from consoles c join platforms p on p.id=c.platform_id
                where c.id=any(%s::uuid[]) and p.code='PS5' and c.deleted_at is null for share of c''', (body.value,)).fetchall()
            if {str(c['id']) for c in consoles} != set(body.value):
                raise unprocessable('validation_error', 'Modo Espectador aceita somente consoles PS5 existentes.')
        if key == 'disabled_platforms':
            known = {r['code'] for r in conn.execute('select code from platforms').fetchall()}
            if not all(isinstance(v, str) and v in known for v in body.value):
                raise unprocessable('validation_error', 'Plataforma desconhecida.')
        if key == 'screen_guard_enabled' and body.value != get_settings(conn)['screen_guard_enabled']:
            # Serializa com join/preparo antes de trocar o contrato global.
            conn.execute('select id from consoles order by id for update')
            if one(conn, """select 1 from game_sessions where status in ('ready','active')
                union all select 1 from console_preparations p join reservations r on r.id=p.reservation_id
                where p.attempt_until>clock_timestamp() or (p.status='ready' and r.status in ('confirmed','active')) limit 1"""):
                raise conflict('console_busy', 'Aguarde o fim das sessões e preparos para alterar a proteção de perfil.')
        occupancy_before = {}
        if key in ('prewake_enabled', 'prep_lead_minutes', 'setup_minutes', 'join_bonus_seconds'):
            agents = all_(conn, 'select id from console_agents order by id')
            occupancy_before = {row['id']: agent_capacity.snapshot(conn, row['id']) for row in agents}
        if key == 'payout_delay_days':
            from ..services import payout_deadline, owner_terms
            streamer_terms.lock(conn)
            streamer_terms.promote(conn)
            payout_deadline.lock(conn, exclusive=True)
            stuck = one(conn, "select payment_id from stripe_transfers where status='sending' order by claimed_at nulls first limit 1")
            if stuck:
                raise conflict('payout_in_progress', f"Aguarde ou concilie a transferência pendente da venda {stuck['payment_id']}.")
        schedule_key = key in ('payment_gateway', 'stripe_payout_weekday', 'stripe_payout_hour')
        previous_value = one(conn, 'select value from global_settings where key=%s', (key,)) if schedule_key or key in ('payout_delay_days', 'streamer_review_auto_release_enabled', 'streamer_review_holidays') else None
        conn.execute('''insert into global_settings(key, value, updated_by) values (%s,%s,%s)
                        on conflict (key) do update set value=excluded.value, updated_by=excluded.updated_by''', (key, Jsonb(body.value), p.user_id))
        if schedule_key and (not previous_value or previous_value['value'] != body.value):
            # Card 597: horário anterior à mudança não dispara lote.
            conn.execute('''insert into global_settings(key, value, updated_by) values (%s,%s,%s)
                            on conflict (key) do update set value=excluded.value, updated_by=excluded.updated_by''',
                         (stripe_payouts.CHANGED_KEY, Jsonb(timeutil.now().isoformat()), p.user_id))
        if key == 'payout_delay_days' and body.value != (previous_value['value'] if previous_value else DEFAULTS[key]):
            payout_deadline.prepare_revised_terms(conn)
            payout_deadline.notify_change(conn, previous_value['value'] if previous_value else DEFAULTS[key],
                                          body.value, timeutil.now().isoformat())
        for agent_id, before in occupancy_before.items():
            agent_capacity.validate(conn, agent_id, previous=before)
        audit_event(conn, 'settings.changed', 'global_settings', key, reason=body.reason, details={'value': body.value, **({'previous_value': previous_value['value'] if previous_value else DEFAULTS[key]} if key in ('payout_delay_days', 'streamer_review_auto_release_enabled', 'streamer_review_holidays') else {})})
        if key == 'payout_delay_days':
            audit_event(conn, 'owner.payout_delay_changed', 'global_settings', key, reason=body.reason,
                        details={'previous_value': previous_value['value'] if previous_value else DEFAULTS[key], 'value': body.value})
    # The transaction has committed; validators above deliberately run uncached.
    invalidate_settings_snapshots()
    return {'ok': True}


@router.get('/policies')
def policies(p: Principal = Depends(ADMIN)):
    with tx() as conn:
        rows = all_(conn, '''
            select pd.*,
                   exists(select 1 from policy_acceptances pa where pa.policy_id=pd.id) as has_acceptances
            from policy_documents pd
            order by pd.kind, pd.created_at desc
        ''')
        for row in rows:
            row['unresolved_markers'] = list(dict.fromkeys(
                legal.unresolved_markers(row.get('title')) + legal.unresolved_markers(row.get('body'))
            ))
        return jsonable(rows)


class PolicyIn(BaseModel):
    kind: str
    version: str = Field(min_length=1, max_length=60)
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=20, max_length=50000)
    publish: bool = True
    requires_legal_review: bool = False
    immediate: bool = False       # só Termos do Streamer: vale já, sem o prazo de aviso
    reason: str = Field(default='', max_length=500)
    change_summary: str = Field(default='', max_length=2000)   # card 655: "o que mudou"


class PolicyDraftUpdateIn(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    body: str = Field(min_length=20, max_length=50000)
    requires_legal_review: bool | None = None
    reason: str = Field(default='', max_length=500)
    change_summary: str | None = Field(default=None, max_length=2000)   # ausente: mantém o que está salvo


def _summary_column(conn, summary: str | None) -> dict:
    """Card 655: o resumo depende da migração 152; nunca é descartado em silêncio."""
    if summary is None:
        return {}
    if not legal.has_column(conn, 'policy_documents', 'change_summary'):
        if summary.strip():
            raise conflict('migration_pending', 'O campo "O que mudou" ainda não está disponível neste banco.')
        return {}
    return {'change_summary': summary.strip() or None}


class PolicyPublishIn(BaseModel):
    reason: str = Field(default='', max_length=500)
    immediate: bool = False


def _immediate_reason(body) -> str:
    reason = body.reason.strip() if body else ''
    if body and body.immediate and len(reason) < 3:
        raise unprocessable('reason_required', 'Informe o motivo da vigência imediata.')
    return reason


@router.get('/policies/streamer-terms')
def streamer_terms_overview(p: Principal = Depends(SUPER)):
    with tx() as conn:
        return jsonable(streamer_terms.overview(conn))


@router.post('/policies', status_code=201)
def publish_policy(body: PolicyIn, p: Principal = Depends(SUPER)):
    if body.kind not in ('terms', 'privacy', 'cancellation', 'owner_terms', 'streamer_terms'):
        raise unprocessable('validation_error', 'Tipo inválido.')
    version = body.version.strip()
    title = body.title.strip()
    if not version or not title:
        raise unprocessable('validation_error', 'Informe versão e título.')
    scheduled = body.publish and body.kind == 'streamer_terms'
    reason = _immediate_reason(body)
    with tx(p.user_id) as conn:
        if scheduled:
            streamer_terms.lock(conn)
        if body.kind == 'owner_terms':
            from ..services import owner_terms, payout_deadline
            owner_terms.lock(conn, exclusive=True)
            payout_deadline.lock(conn, exclusive=True)
        if body.kind == 'owner_terms':
            if body.publish:
                owner_terms.prepare_publication(conn, version)
            elif version == owner_terms.VERSION:
                raise conflict('owner_terms_scheduled', 'A versão 2.1 usa vigência agendada.')
        if body.publish:
            if legal.is_connection_policy_version(version):
                raise conflict('use_connection_setting', 'Requisitos de conexão (MEL-0015-*) devem ser salvos como rascunho e ativados nos Parâmetros do sistema.')
            blockers = legal.policy_activation_blockers(
                get_settings(conn),
                {'version': version, 'title': title, 'body': body.body, 'requires_legal_review': body.requires_legal_review},
            )
            if blockers:
                raise conflict('policy_not_ready', ' '.join(blockers))
            if not scheduled:
                conn.execute('update policy_documents set is_current=false where kind=%s', (body.kind,))
            from ..services import payout_deadline
            frozen_body = body.body if scheduled else payout_deadline.freeze_policy_body(conn, body.kind, version, body.body)
            data = {
                'kind': body.kind, 'version': version, 'title': title, 'body': frozen_body,
                'is_current': not scheduled, 'requires_legal_review': False,
                'published_at': None if scheduled else timeutil.now(),
            }
        else:
            if body.requires_legal_review is False:
                markers = legal.unresolved_markers(title) + legal.unresolved_markers(body.body)
                if markers:
                    raise unprocessable('unresolved_placeholders',
                                        'Resolva todas as lacunas/marcações de minuta antes de concluir a revisão jurídica (' + ', '.join(dict.fromkeys(markers)) + ').')
            data = {
                'kind': body.kind, 'version': version, 'title': title, 'body': body.body,
                'is_current': False, 'requires_legal_review': body.requires_legal_review, 'published_at': None,
            }
        data.update(_summary_column(conn, body.change_summary))
        try:
            row = insert(conn, 'policy_documents', data)
        except psycopg.errors.UniqueViolation:
            raise conflict('version_exists', 'Versão já publicada ou existente.')
        if scheduled:
            row = streamer_terms.publish(conn, row['id'], p.user_id, immediate=body.immediate, reason=reason)
        elif body.publish:
            legal.archive_current(conn, body.kind)
            if body.kind == 'owner_terms' and payout_deadline._numeric_version_at_least(version, (2, 4)):
                payout_deadline.notify_terms_rollout(conn)
    return jsonable(row)


@router.put('/policies/{policy_id}')
def update_policy_draft(policy_id: uuid.UUID, body: PolicyDraftUpdateIn, p: Principal = Depends(SUPER)):
    title = body.title.strip()
    if len(title) < 3:
        raise unprocessable('validation_error', 'Informe o título da política.')
    with tx(p.user_id) as conn:
        doc = one(conn, 'select * from policy_documents where id=%s for update', (policy_id,))
        if not doc:
            raise not_found('Documento não encontrado.')
        if doc['is_current'] or doc['published_at'] is not None:
            raise conflict('policy_immutable', 'Versões já publicadas não podem ser editadas. Crie uma nova versão.')
        if one(conn, 'select 1 from policy_acceptances where policy_id=%s limit 1', (policy_id,)):
            raise conflict('policy_immutable', 'Versões com aceites registrados são imutáveis. Crie uma nova versão.')
        next_review = doc['requires_legal_review'] if body.requires_legal_review is None else body.requires_legal_review
        if next_review is False:
            markers = legal.unresolved_markers(title) + legal.unresolved_markers(body.body)
            if markers:
                raise unprocessable(
                    'unresolved_placeholders',
                    'Resolva todas as lacunas/marcações de minuta antes de concluir a revisão jurídica (' + ', '.join(dict.fromkeys(markers)) + ').',
                )
        row = update(conn, 'policy_documents', policy_id, {
            'title': title,
            'body': body.body,
            'requires_legal_review': next_review,
            **_summary_column(conn, body.change_summary),
        })
    return jsonable(row)


@router.post('/policies/{policy_id}/publish')
def publish_policy_draft(policy_id: uuid.UUID, body: PolicyPublishIn | None = None, p: Principal = Depends(SUPER)):
    reason = _immediate_reason(body)
    with tx(p.user_id) as conn:
        found = one(conn, 'select kind from policy_documents where id=%s', (policy_id,))
        if found and found['kind'] == streamer_terms.KIND:
            streamer_terms.lock(conn)       # antes da linha: mesma ordem de quem põe em vigor
            streamer_terms.promote(conn)
        if found and found['kind'] == 'owner_terms':
            from ..services import owner_terms, payout_deadline
            owner_terms.lock(conn, exclusive=True)
            payout_deadline.lock(conn, exclusive=True)
        doc = one(conn, 'select * from policy_documents where id=%s for update', (policy_id,))
        if not doc:
            raise not_found('Documento não encontrado.')
        if doc['is_current']:
            raise conflict('already_current', 'Esta versão já é a versão vigente.')
        if legal.is_connection_policy_version(doc['version']):
            raise conflict(
                'use_connection_setting',
                'Requisitos de conexão (MEL-0015-*) são ativados nos Parâmetros do sistema (checkout_connection_policy_version), não como política principal de cancelamento.',
            )
        if doc['kind'] == 'owner_terms':
            from ..services import owner_terms
            owner_terms.lock(conn, exclusive=True)
            owner_terms.prepare_publication(conn, doc['version'])
        blockers = legal.policy_activation_blockers(get_settings(conn), doc)
        if blockers:
            raise conflict('policy_not_ready', ' '.join(blockers))
        if doc['kind'] == 'streamer_terms':
            if doc['superseded_at']:
                raise conflict('superseded', 'Esta versão foi substituída antes de valer. Publique uma versão nova.')
            immediate = bool(body and body.immediate)
            if doc['scheduled_for'] and not immediate:
                raise conflict('already_scheduled', 'Esta versão já está agendada.')
            row = streamer_terms.publish(conn, policy_id, p.user_id, immediate=immediate, reason=reason)
        else:
            from ..services import payout_deadline
            conn.execute('update policy_documents set is_current=false where kind=%s', (doc['kind'],))
            frozen_body = payout_deadline.freeze_policy_body(conn, doc['kind'], doc['version'], doc['body'])
            row = update(conn, 'policy_documents', policy_id, {'is_current': True, 'published_at': timeutil.now(), 'body': frozen_body})
            legal.archive_current(conn, doc['kind'])
            if doc['kind'] == 'owner_terms' and payout_deadline._numeric_version_at_least(doc['version'], (2, 4)):
                payout_deadline.notify_terms_rollout(conn)
    return jsonable(row)


# ================================================================== validação de consoles de proprietários
@router.get('/owner-reviews')
def owner_reviews(p: Principal = Depends(ADMIN)):
    """Consoles de proprietários aguardando análise (novos ou alterações de consoles aprovados)."""
    with tx() as conn:
        rows = all_(conn, '''
            select c.id, c.code, c.name, c.model, c.location, c.description, c.is_published, p.code platform_code,
                   c.owner_review_status status, c.owner_review_notes notes, c.owner_submitted_at submitted_at,
                   c.owner_approved_at approved_at, c.owner_pending pending,
                   coalesce(c.owner_onboarding_agent_id, cfg.agent_id) agent_id, ag.name agent_name,
                   u.username owner_username, u.email owner_email, u.full_name owner_name, pa.label psn_label, pa.online_id psn_online_id,
                   pa.status psn_status, cfg.method current_method, cfg.network_route current_route, cfg.resolution current_resolution,
                   cfg.fps current_fps, cfg.bitrate_kbps current_bitrate, cfg.validated_at,
                   r.min_minutes, r.max_minutes, r.rate_unit, r.rate_cents, r.paused
            from consoles c join platforms p on p.id=c.platform_id join users u on u.id=c.owner_user_id
            left join console_connection_configs cfg on cfg.console_id=c.id
            left join console_agents ag on ag.id=coalesce(c.owner_onboarding_agent_id, cfg.agent_id)
            left join psn_accounts pa on pa.id=coalesce(c.owner_requested_psn_account_id, cfg.psn_account_id)
            left join owner_console_rates r on r.console_id=c.id
            where c.owner_user_id is not null and c.deleted_at is null
              and c.owner_review_status in ('submitted','changes_pending')
            order by (c.owner_review_status='submitted') desc, c.owner_submitted_at nulls last''')
        for c in rows:
            c['hours'] = all_(conn, '''select weekday, to_char(opens_at,'HH24:MI') opens_at, to_char(closes_at,'HH24:MI') closes_at
                                       from console_operating_hours where console_id=%s order by weekday, opens_at''', (c['id'],))
            c['windows'] = all_(conn, '''select a.id, g.id game_id, a.status, a.starts_at, a.ends_at, g.title, g.status game_status, g.slug,
                                                g.cover_url, g.banner_url, g.short_description, g.age_rating, g.min_minutes, g.max_minutes
                                         from console_game_assignments a join games g on g.id=a.game_id
                                         where a.console_id=%s and a.status in ('active','pending_review') and a.ends_at > %s
                                         order by a.starts_at''', (c['id'], timeutil.now()))
            c['cloud_binding'] = ps5_cloud.cloud_binding_summary(conn, c['id'])
        return _scrub(p, jsonable(rows))


@router.get('/owner-reviews/agent-pending')
def owner_consoles_without_agent(p: Principal = Depends(ADMIN)):
    """Alerta da equipe: consoles de proprietários sem agente e quantos agentes estão liberados a proprietários."""
    with tx() as conn:
        rows = all_(conn, '''
            select c.id, c.code, c.name, u.full_name owner_name, u.username owner_username, c.owner_review_status status
            from consoles c join users u on u.id=c.owner_user_id
            left join console_connection_configs cfg on cfg.console_id=c.id
            where c.owner_user_id is not null and c.deleted_at is null
              and coalesce(c.owner_onboarding_agent_id, cfg.agent_id) is null
            order by c.created_at''')
        released = one(conn, 'select count(*) n from console_agents where available_to_owners and not is_simulated')['n']
        return jsonable({'consoles': rows, 'released_agents': released})


@router.get('/owner-reviews/detections')
def owner_review_detections(p: Principal = Depends(ADMIN)):
    """Consoles de proprietários com reconhecimentos de jogos enviados e aguardando conferência."""
    with tx() as conn:
        rows = all_(conn, '''
            select c.id, c.code, c.name,
                   u.username owner_username, u.email owner_email, u.full_name owner_name,
                   g.id game_id, g.title, s.detection_submitted_at submitted_at
            from consoles c
            join users u on u.id = c.owner_user_id
            join game_launch_scripts s on s.console_id = c.id
            join games g on g.id = s.game_id
            where c.owner_user_id is not null
              and c.deleted_at is null
              and g.deleted_at is null
              and s.title_id is not null
              and s.detection_submitted_at is not null
              and s.detection_approved_at is null
              and exists (
                  select 1 from console_game_assignments a
                  where a.console_id = c.id
                    and a.game_id = g.id
                    and a.status in ('active', 'pending_review')
                    and a.ends_at > %s
              )
            order by s.detection_submitted_at, c.name, g.title
        ''', (timeutil.now(),))
        grouped: dict = {}
        for r in rows:
            cid = r['id']
            if cid not in grouped:
                grouped[cid] = {
                    'id': cid,
                    'code': r['code'],
                    'name': r['name'],
                    'owner_username': r['owner_username'],
                    'owner_email': r['owner_email'],
                    'owner_name': r['owner_name'],
                    'games': [],
                }
            grouped[cid]['games'].append({
                'game_id': r['game_id'],
                'title': r['title'],
                'submitted_at': r['submitted_at'],
            })
        return jsonable(list(grouped.values()))


class OwnerReviewIn(BaseModel):
    agent_id: uuid.UUID | None = None
    notes: str = Field(default='', max_length=1000)


def _notify_owner_review(conn, cid, approved: bool, notes: str) -> None:
    c = one(conn, 'select name, owner_user_id from consoles where id=%s', (cid,))
    msg = ('A equipe aprovou o cadastro. Abra o portal para aplicar a configuração e validar a conexão antes de publicar.'
           if approved else 'A equipe pediu ajustes antes de liberar o console. ') + (f' Observações: {notes}' if notes else '')
    notifications.notify(conn, str(c['owner_user_id']), 'owner_review',
                         {'console': c['name'], 'resultado': 'aprovado' if approved else 'ajustes necessários', 'mensagem': msg.strip()},
                         dedupe=f'owner_review:{cid}:{int(timeutil.now().timestamp())}', link='/proprietario')


@router.post('/owner-reviews/{cid}/approve')
@multiplayer.translate_conflicts
def approve_owner_console(cid: uuid.UUID, body: OwnerReviewIn, p: Principal = Depends(SUPER)):
    from .owner import _checklist, apply_hours

    try:
        with tx(p.user_id) as conn:
            before = one(conn, 'select guest_psn_account_id from consoles where id=%s and owner_user_id is not null and deleted_at is null', (cid,))
            if not before:
                raise not_found()
            if before['guest_psn_account_id']:
                one(conn, 'select id from psn_accounts where id=%s for update', (before['guest_psn_account_id'],))
            c = one(conn, '''select c.*, cfg.agent_id cfg_agent, cfg.psn_account_id cfg_psn, pf.code platform_code
                             from consoles c join platforms pf on pf.id=c.platform_id
                             left join console_connection_configs cfg on cfg.console_id=c.id
                             where c.id=%s and c.owner_user_id is not null and c.deleted_at is null for update of c''', (cid,))
            if not c:
                raise not_found()
            if c['guest_psn_account_id'] != before['guest_psn_account_id']:
                raise conflict('multiplayer_conflict', 'O vínculo mudou. Atualize e tente novamente.')
            if c['owner_review_status'] != 'submitted':
                raise conflict('not_submitted', 'O proprietário ainda não enviou este console para análise.')
            if c['multiplayer_sale_enabled']:
                multiplayer.validate_guest(conn, cid, c['guest_psn_account_id'], agent_id=body.agent_id or c['owner_onboarding_agent_id'] or c['cfg_agent'])
            if one(conn, 'select 1 from console_game_multiplayer where console_id=%s and decision is null', (cid,)):
                raise conflict('multiplayer_game_pending', 'Decida os pedidos multiplayer antes da aprovação.')
            missing = _checklist(conn, cid, require_psn_login=False)
            if missing:
                raise conflict('incomplete', 'O cadastro ainda tem pendências. ' + ' '.join(missing))
            games = all_(conn, '''select g.title, g.status, g.deleted_at
                                  from console_game_assignments a join games g on g.id=a.game_id
                                  where a.console_id=%s and a.status in ('active','pending_review') and a.ends_at>%s
                                  for share of g''', (cid, timeutil.now()))
            pending_games = sorted({g['title'] for g in games if g['status'] != 'published' or g['deleted_at']})
            if pending_games:
                raise conflict('game_pending_review', 'Revise e publique os jogos vinculados antes de aprovar: ' + ', '.join(pending_games))
            if c['platform_code'] in ('PS4', 'PS5'):
                account = one(conn, 'select status, agent_id from psn_accounts where id=%s for update',
                              (c['owner_requested_psn_account_id'] or c['cfg_psn'],))
                if not account or account['status'] != 'linked':
                    raise conflict('psn_login_required', 'O proprietário precisa concluir o login Sony antes da aprovação.')
            agent = body.agent_id or c['owner_onboarding_agent_id'] or c['cfg_agent']
            if not agent:
                raise unprocessable('agent_required', 'Escolha o agente que vai controlar este console.')
            psn_accounts._agent(conn, agent)
            agent_capacity.validate(conn, agent, candidate=cid)
            if c['platform_code'] in ('PS4', 'PS5') and account['agent_id'] not in (None, agent):
                raise conflict('psn_agent_mismatch', 'Escolha o agente já vinculado à conta PSN ou solicite a correção do vínculo.')
            if body.agent_id and c['is_published'] and str(body.agent_id) != str(c['owner_onboarding_agent_id'] or c['cfg_agent']):
                raise conflict('console_published', 'Despublique o console antes de trocar o agente.')
            conn.execute('update consoles set owner_onboarding_agent_id=%s, agent_capacity_released=false where id=%s', (agent, cid))
            # Conta PSN pedida pelo proprietário passa a usar o agente aprovado (o login Sony é feito por ele).
            if c['owner_requested_psn_account_id']:
                try:
                    with conn.transaction():
                        conn.execute('update psn_accounts set agent_id=%s where id=%s and agent_id is null',
                                     (agent, c['owner_requested_psn_account_id']))
                except psycopg.errors.UniqueViolation:
                    raise conflict('psn_label_taken', 'Já existe uma conta PSN com esse nome neste agente. Peça ao proprietário para renomear.')
            rate = (c['owner_pending'] or {}).get('rate')
            if rate:
                scheduling.validate_booking_minutes(rate['min_minutes'])
                conn.execute('''insert into owner_console_rates(console_id, min_minutes, max_minutes, rate_unit, rate_cents)
                                values (%s,%s,%s,%s,%s) on conflict (console_id) do update set min_minutes=excluded.min_minutes,
                                max_minutes=excluded.max_minutes, rate_unit=excluded.rate_unit, rate_cents=excluded.rate_cents''',
                             (cid, rate['min_minutes'], rate['max_minutes'], rate['rate_unit'], rate['rate_cents']))
            conn.execute("update console_game_assignments set status='active', updated_by=%s where console_id=%s and status='pending_review'",
                         (p.user_id, cid))
            catalog_service.invalidate_after_commit(conn)
            hours = (c['owner_pending'] or {}).get('hours')
            if hours is not None:
                apply_hours(conn, cid, hours)
            n = timeutil.now()
            conn.execute('''update consoles set owner_review_status='approved', owner_review_notes=%s, owner_reviewed_at=%s,
                            owner_reviewed_by=%s, owner_approved_at=coalesce(owner_approved_at, %s),
                            owner_pending = owner_pending - 'rate' - 'hours'   -- conexão: aplicada no "Aplicar e testar" do proprietário
                            where id=%s''', (body.notes, n, p.user_id, n, cid))
            ps5_cloud.approve_owner_cloud_binding(conn, cid, p.user_id)
            audit_event(conn, 'owner.console_approved', 'consoles', cid, reason=body.notes, details={'agent_id': str(agent)})
            _notify_owner_review(conn, cid, True, body.notes)
    except psycopg.errors.ExclusionViolation:
        raise conflict('overlap', 'Uma janela pedida pelo proprietário conflita com outra do mesmo jogo já ativa neste console. Recuse e peça ajuste.')
    return {'ok': True}


@router.post('/owner-reviews/{cid}/await-capacity')
def return_for_capacity(cid: uuid.UUID, body: OwnerReviewIn, p: Principal = Depends(ADMIN)):
    notes = body.notes.strip()
    if len(notes) < 5:
        raise unprocessable('notes_required', 'Informe ao proprietário quais horários precisam de ajuste.')
    with tx(p.user_id) as conn:
        row = one(conn, '''
            select id from consoles where id=%s and owner_user_id is not null
            and owner_review_status='submitted' and deleted_at is null for update
        ''', (cid,))
        if not row:
            raise conflict('not_submitted', 'O console precisa estar em análise.')
        conn.execute('''
            update consoles set owner_review_status='changes_pending', owner_review_notes=%s,
            owner_reviewed_at=%s, owner_reviewed_by=%s where id=%s
        ''', (notes, timeutil.now(), p.user_id, cid))
        audit_event(conn, 'owner.console_awaiting_capacity', 'consoles', cid, reason=notes)
        _notify_owner_review(conn, cid, False, notes)
    return {'ok': True}


@router.post('/owner-reviews/{cid}/reject')
def reject_owner_console(cid: uuid.UUID, body: OwnerReviewIn, p: Principal = Depends(ADMIN)):
    if len(body.notes.strip()) < 5:
        raise unprocessable('notes_required', 'Explique ao proprietário o que precisa ser ajustado.')
    with tx(p.user_id) as conn:
        c = one(conn, 'select * from consoles where id=%s and owner_user_id is not null and deleted_at is null for update', (cid,))
        if not c:
            raise not_found()
        if c['owner_approved_at'] is not None:
            # Console já aprovado: descarta as alterações pedidas; se estiver no ar, segue com a versão aprovada.
            conn.execute("update console_game_assignments set status='cancelled' where console_id=%s and status='pending_review'", (cid,))
            catalog_service.invalidate_after_commit(conn)
        # Sempre "reprovado": o proprietário vê o motivo, corrige e reenvia (testes e publicação ficam bloqueados até lá).
        status = 'rejected'
        # Console nunca aprovado: a proposta (conexão, horários) é o próprio cadastro em ajuste e fica; aprovado: descarta.
        conn.execute('''update consoles set owner_review_status=%s, owner_review_notes=%s, owner_reviewed_at=%s, owner_reviewed_by=%s,
                        owner_pending=case when owner_approved_at is null then owner_pending else '{}'::jsonb end where id=%s''',
                     (status, body.notes.strip(), timeutil.now(), p.user_id, cid))
        audit_event(conn, 'owner.console_rejected', 'consoles', cid, reason=body.notes)
        _notify_owner_review(conn, cid, False, body.notes.strip())
    return {'ok': True, 'status': status}


# ================================================================== repasses aos proprietários
@router.get('/stripe-accounts')
def stripe_accounts_status(p: Principal = Depends(ADMIN)):
    """Card 597 (pacote 2): situação do cadastro de quem recebe (modo teste). Sem e-mail nem documento."""
    _require_money(p)
    with tx() as conn:
        return jsonable(stripe_accounts.admin_listing(conn))


@router.get('/stripe-splits')
def stripe_splits_list(p: Principal = Depends(ADMIN)):
    """Card 597 (pacote 3): divisão por venda paga no Stripe de teste."""
    _require_money(p)
    with tx() as conn:
        return jsonable(stripe_splits.admin_listing(conn))


@router.get('/stripe-batches')
def stripe_batches_list(p: Principal = Depends(ADMIN)):
    """Card 597 (pacote 4): últimos lotes semanais."""
    _require_money(p)
    with tx() as conn:
        return jsonable(stripe_payouts.admin_listing(conn))


def _require_superadmin_only(p: Principal) -> None:
    if not p.has('superadmin'):
        raise forbidden('Somente superadministradores veem a conciliação do Stripe.')


@router.get('/stripe-reconciliation')
def stripe_reconciliation_pending(p: Principal = Depends(ADMIN)):
    """Card 597 (pacote 6): pendências registradas no sistema (sem consultar o Stripe)."""
    _require_superadmin_only(p)
    with tx() as conn:
        return jsonable(stripe_reconciliation.pending(conn))


@router.get('/stripe-reconciliation/stripe')
def stripe_reconciliation_check(p: Principal = Depends(ADMIN)):
    """Card 597 (pacote 6): conferência no Stripe de teste, só leitura, quando pedida."""
    _require_superadmin_only(p)
    security.rate_limit(f'stripe-reconciliation:{p.user_id}', 6, 600)
    result = stripe_reconciliation.check()
    with tx() as conn:
        audit_event(conn, 'payment.stripe_reconciliation_checked', 'stripe_reconciliation', None,
                    details={'differences': len(result['differences']), 'partial': result['partial']})
    return jsonable(result)


@router.get('/stripe-batches/{batch_id}/report')
def stripe_batch_report(batch_id: uuid.UUID, p: Principal = Depends(ADMIN)):
    """Card 597 (pacote 6): fotografia do lote gravada no fechamento."""
    _require_superadmin_only(p)
    with tx() as conn:
        report = stripe_reconciliation.batch_report(conn, batch_id)
        if report:
            audit_event(conn, 'payment.stripe_report_viewed', 'stripe_batches', batch_id)
    if not report:
        raise not_found('Este lote não tem relatório.')
    return report


class StripeTransferIn(BaseModel):
    reason: str = Field(max_length=500)


@router.post('/stripe-splits/{payment_id}/transfer')
def stripe_splits_transfer(payment_id: uuid.UUID, body: StripeTransferIn, p: Principal = Depends(SUPER)):
    """Cria as transferências de teste desta venda. Repetir nunca paga duas vezes."""
    security.rate_limit(f'stripe-transfer:{p.user_id}', 30, 600)
    reason = body.reason.strip()
    if len(reason) < 5:
        raise unprocessable('validation_error', 'Informe o motivo (ao menos 5 caracteres).')
    return {'results': stripe_splits.transfer(payment_id, p.user_id, reason)}


@router.post('/stripe-splits/{payment_id}/divergences/{transfer_id}/resolve')
def stripe_divergence_resolve(payment_id: uuid.UUID, transfer_id: str, body: StripeTransferIn,
                              p: Principal = Depends(SUPER)):
    """Baixa de transferência divergente já revertida no Stripe."""
    security.rate_limit(f'stripe-transfer:{p.user_id}', 30, 600)
    reason = body.reason.strip()
    if len(reason) < 5:
        raise unprocessable('validation_error', 'Informe o motivo (ao menos 5 caracteres).')
    stripe_splits.resolve_divergence(payment_id, transfer_id, p.user_id, reason)
    return {'resolved': True}


class StripeUnlinkIn(BaseModel):
    reason: str = Field(min_length=5, max_length=500)


@router.post('/stripe-accounts/{user_id}/unlink')
def stripe_account_unlink(user_id: uuid.UUID, body: StripeUnlinkIn, p: Principal = Depends(SUPER)):
    """Card 597: desfaz um cadastro feito errado (superadministrador, com motivo)."""
    reason = body.reason.strip()
    if len(reason) < 5:   # só espaços não é motivo
        raise unprocessable('validation_error', 'Informe o motivo (ao menos 5 caracteres).')
    stripe_accounts.unlink(user_id, p.user_id, reason)
    return {'ok': True}


class PayoutApprovalEvidenceIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    approved_at: AwareDatetime
    reason: str = Field(..., min_length=5, max_length=500)


@router.get('/payouts/missing-approval')
def payout_missing_approval(p: Principal = Depends(ADMIN)):
    """Pendências de pagamento sem data de aprovação para revisão administrativa."""
    _require_money(p)
    with tx() as conn:
        rows = all_(conn, """select pm.id, pm.reservation_id, r.code, pm.provider, pm.status
            from payments pm join reservations r on r.id=pm.reservation_id
            where not pm.is_duplicate and pm.status in ('approved','refunded','charged_back')
              and pm.approved_at is null
              and not exists (select 1 from owner_payouts po join owner_settlements st on st.id=po.settlement_id where st.reservation_id=pm.reservation_id and po.status <> 'cancelled')
              and not exists (select 1 from streamer_commissions sc where sc.reservation_id=pm.reservation_id and sc.payout_id is not null)
              and not exists (select 1 from stripe_transfers tr where tr.payment_id=pm.id and tr.status <> 'cancelled')
              and (
                exists (select 1 from owner_settlements st where st.reservation_id=pm.reservation_id
                        and st.status in ('held','eligible')) or
                exists (select 1 from streamer_commissions st where st.reservation_id=pm.reservation_id
                        and st.status in ('held','eligible')))
            order by pm.created_at, pm.id limit 300""")
        return jsonable(rows)


@router.post('/payouts/missing-approval/{payment_id}')
def payout_record_approval(payment_id: uuid.UUID, body: PayoutApprovalEvidenceIn, p: Principal = Depends(SUPER)):
    """Registra data comprovada sem remover retenções; o prazo normal continua aplicável."""
    reason = body.reason.strip()
    if len(reason) < 5:
        raise unprocessable('validation_error', 'Informe a comprovação da data de aprovação.')
    if body.approved_at > timeutil.now():
        raise unprocessable('validation_error', 'A data de aprovação não pode estar no futuro.')
    with tx(p.user_id) as conn:
        row = one(conn, 'select id, reservation_id, status, approved_at, created_at, is_duplicate from payments where id=%s for update', (payment_id,))
        if not row:
            raise not_found('Pagamento não encontrado.')
        if row['is_duplicate'] or row['status'] not in ('approved', 'refunded', 'charged_back') or row['approved_at'] is not None:
            raise conflict('approval_review_unavailable', 'Pagamento não está pendente de data de aprovação.')
        if body.approved_at < row['created_at']:
            raise unprocessable('validation_error', 'A data de aprovação é anterior à criação do pagamento.')
        if one(conn, """select 1 where exists (select 1 from owner_payouts po join owner_settlements st on st.id=po.settlement_id where st.reservation_id=%s and po.status <> 'cancelled') or exists (select 1 from streamer_commissions sc where sc.reservation_id=%s and sc.payout_id is not null) or exists (select 1 from stripe_transfers tr where tr.payment_id=%s and tr.status <> 'cancelled')""", (row['reservation_id'], row['reservation_id'], payment_id)):
            raise conflict('approval_review_unavailable', 'Já existe repasse para este pagamento.')
        if not one(conn, """select 1 from payments pm where pm.id=%s and (
            exists (select 1 from owner_settlements st where st.reservation_id=pm.reservation_id and st.status in ('held','eligible')) or
            exists (select 1 from streamer_commissions st where st.reservation_id=pm.reservation_id and st.status in ('held','eligible')))""", (payment_id,)):
            raise conflict('approval_review_unavailable', 'Não há repasse pendente para este pagamento.')
        conn.execute('update payments set approved_at=%s where id=%s', (body.approved_at, payment_id))
        audit_event(conn, 'payment.approval_date_verified', 'payments', payment_id, reason=reason,
                    details={'approved_at': body.approved_at.isoformat(), 'previous_approved_at': None})
    return {'ok': True}


@router.get('/payout-reminder')
def payout_reminder_summary(p: Principal = Depends(ADMIN)):
    """Card 585: quantidade, valor e prazo do que há a repassar, para o popup do painel."""
    _require_money(p)
    with tx() as conn:
        return payout_reminder.summary(
            conn, include_owners=p.has('superadmin') or is_allowed(p.permissions, menu_key('repasses')))


@router.get('/owner-payouts')
def owner_payouts_list(status: str = 'open', search: str = Query('', max_length=120),
                       date_from: date | None = None, date_to: date | None = None,
                       view: Literal['real', 'test', 'check'] = 'real',
                       p: Principal = Depends(ADMIN)):
    """Repasses. 'open' = aguardando pagamento manual, sem destino ou com falha; mostra o destino completo para pagar."""
    _require_money(p)
    from ..services import owner_payouts as op, payout_discounts
    statuses = ['awaiting_manual', 'waiting_destination', 'failed', 'scheduled'] if status == 'open' else [status]
    start = datetime.combine(date_from, time.min, timeutil.TZ) if date_from else None
    end = datetime.combine(date_to, time.max, timeutil.TZ) if date_to else None
    needle = search.strip().lower()
    with tx() as conn:
        # 'check' é o complemento de real e teste: nenhum repasse pode sumir do admin continuando devido.
        # Cupom integral liberado é dinheiro a pagar de verdade: aparece na visão padrão, marcado à parte.
        origin = {'real': op.FUNDED_SETTLEMENT, 'test': op.TEST_ONLY_SETTLEMENT,
                  'check': f'not {op.FUNDED_SETTLEMENT} and not {op.TEST_ONLY_SETTLEMENT}'}[view]
        rows = all_(conn, f'''
            select po.*, u.username owner_username, u.email owner_email, g.title game, s.ended_at session_ended_at, r.code reservation_code,
                   {op.COUPON_FUNDED_SETTLEMENT} platform_funded
            from owner_payouts po join users u on u.id=po.owner_user_id join owner_settlements st on st.id=po.settlement_id
            join reservations r on r.id=st.reservation_id join games g on g.id=r.game_id join game_sessions s on s.id=st.session_id
            where ({origin}) and (%s or po.status = any(%s))
              and (%s or po.status not in ('awaiting_manual','failed','scheduled')
                   or (s.ended_at <= %s and {op.MATURE_PAYMENT}))
              and (%s::timestamptz is null or s.ended_at >= %s)
              and (%s::timestamptz is null or s.ended_at <= %s)
              and strpos(lower(concat_ws(' ', u.username, u.email, g.title, r.code)), %s) > 0
            order by case when %s = 'paid' then po.scheduled_for end desc, po.scheduled_for, po.id limit 300''',
                    (status == 'all', statuses, view == 'check', timeutil.now() - op.PAYOUT_DELAY, timeutil.now(), start, start, end, end, needle, status))
        for row in rows:
            row['is_test'] = view == 'test'
            row['test_payout'] = view == 'test' and op.test_allowed(row['owner_user_id'])
            if row['status'] in ('awaiting_manual', 'failed'):
                d = op.destination(conn, row['owner_user_id'])
                row['destination'] = d['data'] if d else None
            if row['status'] != 'paid' and view != 'test':
                # Card 661: prévia do desconto se este repasse for o próximo a ser pago.
                row['pending_discount_cents'] = payout_discounts.preview(
                    conn, 'owner', row['owner_user_id'], row['amount_cents'])
                row['net_cents'] = row['amount_cents'] - row['pending_discount_cents']
        if any(r['status'] in ('awaiting_manual', 'failed') for r in rows):
            audit_event(conn, 'owner.payout_destinations_viewed', 'owner_payouts', None, details={'count': len(rows)})
        return jsonable(rows)


@router.get('/owner-payouts/review')
def owner_payout_reviews(p: Principal = Depends(ADMIN)):
    """Retidas para revisão e, também, devidas sem repasse cuja origem não é real nem só de teste."""
    _require_money(p)
    with tx() as conn:
        return jsonable(owner_settlements.list_review_queue(conn))


@router.get('/owner-payouts/review/decisions')
def owner_payout_review_decisions(limit: int = Query(50, ge=1, le=200), p: Principal = Depends(ADMIN)):
    """Histórico imutável de decisões de revisão de apurações retidas."""
    _require_money(p)
    with tx() as conn:
        return jsonable(owner_settlements.list_review_decisions(conn, limit=limit))


class SettlementReleaseIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    reason: str = Field(..., min_length=1, max_length=500)
    expected_version: int = Field(..., ge=1)
    expected_owner_cents: int | None = Field(default=None, ge=0)
    expected_cause: str | None = Field(default=None, max_length=80)
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=128)


class SettlementRejectIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    reason: str = Field(..., min_length=1, max_length=500)
    expected_version: int = Field(..., ge=1)
    expected_owner_cents: int | None = Field(default=None, ge=0)
    expected_cause: str | None = Field(default=None, max_length=80)
    confirm_definitive: bool = False
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=128)


@router.post('/owner-payouts/review/{settlement_id}/release')
def owner_payout_review_release(
    settlement_id: uuid.UUID,
    body: SettlementReleaseIn,
    request: Request,
    p: Principal = Depends(ADMIN),
):
    _require_money(p)
    key = body.idempotency_key or (request.headers.get('Idempotency-Key') or '').strip()
    if not key:
        raise unprocessable('idempotency_key_required', 'Informe a chave de idempotência.')
    with tx(p.user_id) as conn:
        result = owner_settlements.decide_settlement(
            conn,
            settlement_id,
            action='release',
            actor_user_id=p.user_id,
            reason=body.reason,
            expected_version=body.expected_version,
            idempotency_key=key,
            expected_owner_cents=body.expected_owner_cents,
            expected_cause=body.expected_cause,
        )
    return jsonable(result)


@router.post('/owner-payouts/review/{settlement_id}/reject')
def owner_payout_review_reject(
    settlement_id: uuid.UUID,
    body: SettlementRejectIn,
    request: Request,
    p: Principal = Depends(ADMIN),
):
    _require_money(p)
    key = body.idempotency_key or (request.headers.get('Idempotency-Key') or '').strip()
    if not key:
        raise unprocessable('idempotency_key_required', 'Informe a chave de idempotência.')
    with tx(p.user_id) as conn:
        result = owner_settlements.decide_settlement(
            conn,
            settlement_id,
            action='reject',
            actor_user_id=p.user_id,
            reason=body.reason,
            expected_version=body.expected_version,
            idempotency_key=key,
            expected_owner_cents=body.expected_owner_cents,
            expected_cause=body.expected_cause,
            confirm_definitive=body.confirm_definitive,
        )
    return jsonable(result)


class PayoutPaidIn(BaseModel):
    proof_url: str | None = Field(default=None, max_length=500)
    notes: str = Field(default='', max_length=500)
    expected_net_cents: int | None = Field(default=None, ge=0, le=2_147_483_647)


@router.post('/owner-payouts/{pid}/mark-paid')
def owner_payout_paid(pid: uuid.UUID, body: PayoutPaidIn, p: Principal = Depends(ADMIN)):
    _require_money(p)
    from ..services import owner_payouts as op
    if body.proof_url and not body.proof_url.lower().startswith('https://'):
        raise unprocessable('invalid_proof', 'Informe o link do comprovante (https).')
    with tx(p.user_id) as conn:
        op.mark_paid(conn, pid, p.user_id, body.proof_url, body.notes, body.expected_net_cents)
    return {'ok': True}


@router.post('/diagnostics/download')
def download_diagnostics(hours: int = Query(24, ge=1, le=72), p: Principal = Depends(SUPER)):
    """Card 574: logs recentes redigidos. POST (CSRF) só para superadmin; cada download fica na auditoria."""
    security.rate_limit(f'diagnostics:{p.user_id}', 6, 600)
    content, sources = diagnostics.build(hours)
    with tx() as conn:
        audit_event(conn, 'admin.diagnostics_downloaded', None, None, details={'hours': hours, 'sources': sources, 'bytes': len(content.encode())})
    name = f'timedefora-diagnostico-{timeutil.local(timeutil.now()):%Y%m%d-%H%M}.txt'
    return JSONResponse({'filename': name, 'content': content}, headers={'Cache-Control': 'no-store'})


# ================================================================== simulador de pagamentos
from . import payment_lab  # noqa: E402,F401  (registra as rotas /admin/payment-lab no router acima)
from . import streamers as streamer_routes  # noqa: E402,F401  (card 499: rotas /admin/streamers)
from . import payout_discounts as payout_discount_routes  # noqa: E402,F401  (card 661)


class MultiplayerDecisionIn(BaseModel):
    approved: StrictBool
    notes: str = Field(default='', max_length=1000)


@router.put('/owner-reviews/{cid}/games/{game_id}/multiplayer')
@multiplayer.translate_conflicts
def decide_multiplayer_game(cid: uuid.UUID, game_id: uuid.UUID, body: MultiplayerDecisionIn, p: Principal = Depends(SUPER)):
    if not body.approved and len(body.notes.strip()) < 5:
        raise unprocessable('reason_required', 'Informe o motivo da recusa.')
    with tx(p.user_id) as conn:
        console = one(conn, 'select owner_review_status from consoles where id=%s for update', (cid,))
        if not console or console['owner_review_status'] != 'submitted':
            raise conflict('not_submitted', 'O console precisa estar em análise.')
        row = one(conn, """update console_game_multiplayer set decision=%s, decided_by=%s,
            decided_at=now(), notes=%s where console_id=%s and game_id=%s and decision is null returning console_id""",
            ('approved' if body.approved else 'rejected', p.user_id, body.notes.strip(), cid, game_id))
        if not row:
            raise not_found()
        audit_event(conn, 'admin.multiplayer_game_decided', 'consoles', cid, reason=body.notes.strip())
    return {'ok': True}


@router.get('/owner-reviews/{cid}/multiplayer')
def review_multiplayer(cid: uuid.UUID, p: Principal = Depends(SUPER)):
    with tx() as conn:
        if not one(conn, 'select 1 from consoles where id=%s and deleted_at is null', (cid,)):
            raise not_found()
        rows = all_(conn, """select m.game_id, g.title, m.decision, m.notes, m.requested_at, m.decided_at
                         from console_game_multiplayer m join games g on g.id=m.game_id where m.console_id=%s""", (cid,))
    return jsonable(rows)


class AdminMultiplayerIn(BaseModel):
    enabled: StrictBool
    guest_psn_account_id: uuid.UUID | None = None
    reason: str = Field(min_length=5, max_length=500)


@router.put('/consoles/{cid}/multiplayer')
@multiplayer.translate_conflicts
def admin_configure_multiplayer(cid: uuid.UUID, body: AdminMultiplayerIn, p: Principal = Depends(SUPER)):
    with tx(p.user_id) as conn:
        preliminary = one(conn, 'select guest_psn_account_id from consoles where id=%s and deleted_at is null', (cid,))
        if not preliminary:
            raise not_found()
        guest_to_lock = body.guest_psn_account_id if body.enabled else preliminary['guest_psn_account_id']
        if guest_to_lock:
            one(conn, 'select id from psn_accounts where id=%s for update', (guest_to_lock,))
        conn.execute("select pg_advisory_xact_lock(hashtext('mel0049-multiplayer'))")
        c = one(conn, 'select * from consoles where id=%s and deleted_at is null for update', (cid,))
        if not c:
            raise not_found()
        if body.enabled:
            if c['owner_user_id'] is not None:
                multiplayer.require_access(conn, c['owner_user_id'])
            elif not multiplayer.allowed(conn, p.user_id):
                raise not_found()
        if body.enabled:
            if not body.guest_psn_account_id:
                raise unprocessable('multiplayer_guest_required', 'Selecione a conta B.')
            multiplayer.validate_guest(conn, cid, body.guest_psn_account_id)
        elif one(conn, """select 1 from reservations where console_id=%s and player_count=2
                          and status in ('pending_payment','confirmed','active') and ends_at>now()""", (cid,)):
            raise conflict('multiplayer_future_reservations', 'Há reservas multiplayer futuras ou em andamento.')
        conn.execute('update consoles set multiplayer_sale_enabled=%s, guest_psn_account_id=%s, multiplayer_primary_suspended=false, multiplayer_primary_needs_review=false where id=%s',
                     (body.enabled, body.guest_psn_account_id if body.enabled else None, cid))
        if c['owner_approved_at']:
            conn.execute("update consoles set owner_review_status='changes_pending' where id=%s", (cid,))
        audit_event(conn, 'admin.multiplayer_changed', 'consoles', cid, reason=body.reason)
    return {'ok': True}


@router.put('/consoles/{cid}/games/{game_id}/multiplayer')
@multiplayer.translate_conflicts
def admin_multiplayer_game(cid: uuid.UUID, game_id: uuid.UUID, body: MultiplayerDecisionIn, p: Principal = Depends(SUPER)):
    if not body.approved and len(body.notes.strip()) < 5:
        raise unprocessable('reason_required', 'Informe o motivo da recusa.')
    with tx(p.user_id) as conn:
        c = one(conn, 'select * from consoles where id=%s and deleted_at is null for update', (cid,))
        if not c or c['owner_user_id'] is not None or not multiplayer.allowed(conn, p.user_id):
            raise not_found()
        if not c['multiplayer_sale_enabled'] or not one(conn, "select 1 from console_game_assignments where console_id=%s and game_id=%s and status='active'", (cid,game_id)):
            raise conflict('multiplayer_assignment_required', 'Habilite a venda e vincule o jogo primeiro.')
        conn.execute("""insert into console_game_multiplayer(console_id,game_id,requested_by,decision,decided_by,decided_at,notes)
          values (%s,%s,%s,%s,%s,now(),%s) on conflict(console_id,game_id) do update set
          decision=excluded.decision, decided_by=excluded.decided_by, decided_at=excluded.decided_at, notes=excluded.notes""",
          (cid,game_id,p.user_id,'approved' if body.approved else 'rejected',p.user_id,body.notes.strip()))
        audit_event(conn, 'admin.multiplayer_game_decided', 'consoles', cid, reason=body.notes.strip())
    return {'ok': True}
