"""Cadastro e consultas restritas ao proprietário."""
import json
import re
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb
from dataclasses import replace

from fastapi import APIRouter, Depends, Header, Query, Request
from pydantic import ConfigDict, BaseModel, Field, StrictBool, ValidationError

from ..services import connection_config, owner_terms, multiplayer
from ..core.context import actor_ip_var
from ..core import security, timeutil
from ..core.db import all_, audit_event, insert, one, tx
from ..core.deps import Principal, authorize_staff, verified_user
from ..core.errors import conflict, forbidden, not_found, unprocessable
from ..services import agent_capacity, game_offerings, notifications, owners as owner_program, ps_app_link, ps5_cloud, psapp_cleanup, psapp_flow, psapp_inventory, psn_link_gates, profile_policy
from ..services import catalog as catalog_service
from ..services import owner_payouts, refund_receipts, retained_values, stripe_accounts
from ..services.owner_payouts import TEST_ONLY_SETTLEMENT
from ..services.owner_settlements import owner_status_message
from ..services.consoles import console_ref, retire_console
from .common import DeleteIn, jsonable
from . import admin, psn_accounts

router = APIRouter(prefix='/owner', tags=['owner'])


VIEW_OWNER_HEADER = 'x-view-owner'


def invited_owner(request: Request, p: Principal = Depends(verified_user)) -> Principal:
    if p.has('superadmin'):
        # Superadministrador visualiza o portal de um proprietário escolhido, somente leitura.
        if request.method != 'GET':
            raise forbidden('Visualização do portal do proprietário é somente leitura para a equipe.')
        authorize_staff(p, 'superadmin', request.method, request.scope['route'].path, require_mfa=True)
        try:
            owner_id = UUID(request.headers.get(VIEW_OWNER_HEADER, ''))
        except ValueError:
            raise unprocessable('owner_required', 'Escolha o proprietário que deseja visualizar.')
        with tx() as conn:
            if not one(conn, '''select 1 from users u join role_assignments ra on ra.user_id=u.id and ra.revoked_at is null
                                join roles r on r.id=ra.role_id and r.code='owner' where u.id=%s and u.deleted_at is null''', (owner_id,)):
                raise not_found('Proprietário não encontrado.')
        request.state.owner_view_by_staff = True
        return replace(p, user_id=str(owner_id), roles={'owner'})
    if 'owner' not in p.roles or p.is_staff:
        raise forbidden()
    return p


def current_terms(conn, lock: bool = False) -> dict:
    if lock:
        owner_terms.lock(conn)
    return owner_program.current_terms(conn)


class SelfEnrollIn(BaseModel):
    policy_version_id: UUID
    accepted_sections: list[int] = Field(max_length=50)
    password: str = Field(min_length=1, max_length=128)
    text_hash: str = Field(pattern=r'^[0-9a-f]{64}$')


@router.get('/program-terms')
def program_terms(p: Principal = Depends(verified_user)):
    """Termos do proprietário vigentes (com cláusulas) para a adesão; diz se o usuário já aceitou esta versão."""
    with tx() as conn:
        terms = owner_program.current_terms(conn)
        accepted = one(conn, '''select accepted_at from policy_acceptances
                                where user_id=%s and policy_id=%s and context='owner_enrollment' ''', (p.user_id, terms['id']))
        previously = one(conn, """select 1 from policy_acceptances
                                  where user_id=%s and context='owner_enrollment' limit 1""", (p.user_id,))
        notice = owner_terms.notice(conn)
        if notice:
            candidate = one(conn, "select id, version, title, body, published_at from policy_documents where kind='owner_terms' and version=%s and not requires_legal_review",
                            (owner_terms.VERSION,))
            if candidate:
                notice = {**notice, 'body': owner_program.legal.render(conn, candidate['body']), 'title': candidate['title']}
            else:
                notice = None
    return jsonable({**terms, 'accepted_at': accepted['accepted_at'] if accepted else None,
                     'notice': notice, 'is_owner': 'owner' in p.roles, 'is_staff': p.is_staff,
                     'previously_accepted': previously is not None})


@router.post('/self-enroll')
def self_enroll(body: SelfEnrollIn, p: Principal = Depends(verified_user)):
    """Adesão ao programa: aceite de todas as cláusulas + senha. Libera o portal do proprietário."""
    with tx(p.user_id) as conn:
        return owner_program.enroll(conn, p, body.policy_version_id, body.accepted_sections, body.password, actor_ip_var.get(), body.text_hash)


@router.get('/terms')
def terms(p: Principal = Depends(invited_owner)):
    with tx() as conn:
        policy = current_terms(conn)
        accepted = one(conn, '''
            select accepted_at from policy_acceptances
            where user_id=%s and policy_id=%s and context='owner_enrollment'
        ''', (p.user_id, policy['id']))
    return jsonable({**policy, 'accepted_at': accepted['accepted_at'] if accepted else None})


class EnrollmentIn(SelfEnrollIn):
    accepted: StrictBool


@router.post('/terms/accept')
def accept_terms(body: EnrollmentIn, p: Principal = Depends(invited_owner)):
    if not body.accepted:
        raise unprocessable('acceptance_required', 'Confirme explicitamente o aceite dos termos.')
    with tx(p.user_id) as conn:
        return owner_program.reaccept_terms(conn, p, body.policy_version_id, body.accepted_sections,
                                           body.password, actor_ip_var.get(), body.text_hash)


@router.post('/enrollment')
def enroll(body: EnrollmentIn, p: Principal = Depends(invited_owner)):
    if not body.accepted:
        raise unprocessable('acceptance_required', 'Confirme explicitamente o aceite dos termos.')
    with tx(p.user_id) as conn:
        return owner_program.enroll(conn, p, body.policy_version_id, body.accepted_sections, body.password,
                                    actor_ip_var.get(), body.text_hash)


def enrolled_owner(request: Request, p: Principal = Depends(invited_owner)) -> Principal:
    if getattr(request.state, 'owner_view_by_staff', False):
        return p   # visualização somente leitura da equipe: não depende do aceite do proprietário
    # Consulta de valores/histórico e retirada da oferta não podem depender de consentimento.
    with tx() as conn:
        plan = owner_terms.rollout(owner_terms.get_settings(conn), timeutil.now())
        terms = owner_terms.document(conn)
        path = request.scope['route'].path
        withdrawal = path.endswith('/unpublish')
        receiving = path.endswith('/payout-destination') or path.endswith('/payout-destination/confirmation')
        if (plan and plan['active'] and (request.method == 'GET' or withdrawal)) or (
            terms and owner_terms.is_payout_terms(terms['version']) and
            (request.method == 'GET' or withdrawal or receiving)
        ):
            return p
        owner_terms.require_current_acceptance(conn, p.user_id)
    return p


@router.get('/psn-accounts')
def accounts(p: Principal = Depends(enrolled_owner)):
    with tx() as conn:
        rows = all_(conn, '''
            select a.id, a.label, a.online_id, a.status, a.last_check_at, a.agent_id, (a.sony_tested_at is not null) sony_tested,
                   coalesce(l.state,'incomplete') app_link_status,
                   coalesce(l.cleanup_pending,false) app_link_cleanup_pending,
                   ''' + psn_link_gates.recorded_sql('a', 'l') + ', ' + psn_accounts.disabled_by_team_sql('a') + '''
            from psn_accounts a
            left join psapp_links l on l.psn_account_id=a.id
            where a.owner_user_id=%s and (not a.multiplayer_guest or %s) order by a.label
        ''', (p.user_id, multiplayer.allowed(conn, p.user_id)))
        if multiplayer.allowed(conn, p.user_id):
            guests = {str(row['id']) for row in all_(conn, 'select id from psn_accounts where owner_user_id=%s and multiplayer_guest', (p.user_id,))}
            for row in rows:
                row['multiplayer_guest'] = str(row['id']) in guests
        return jsonable(psn_link_gates.finish_rows(conn, rows))


class Ps5QueryIn(BaseModel):
    console_id: UUID | None = None


@router.post('/psn-accounts/{account_id}/ps5-query')
def query_ps5(account_id: UUID, body: Ps5QueryIn, p: Principal = Depends(enrolled_owner)):
    """Etapa final do vínculo PSN: o servidor recusa a consulta fora de ordem (Sony testada e PlayStation App)."""
    if body.console_id is not None:
        with tx() as conn:
            owned_console(conn, body.console_id, p.user_id)
    return psn_accounts.query_ps5_devices(account_id, p.user_id, body.console_id)


@router.get('/psn-accounts/{account_id}/app-link/notice')
def app_link_notice(account_id: UUID, p: Principal = Depends(enrolled_owner)):
    return psapp_flow.notice_for(p, account_id, owner_scope=True)


@router.post('/psn-accounts/{account_id}/app-link/start')
def start_app_link(account_id: UUID, body: ps_app_link.StartIn,
                   p: Principal = Depends(enrolled_owner)):
    prepare_owner_agent(None, p.user_id, account_id=account_id)
    return psapp_flow.start(p, account_id, body, owner_scope=True)


@router.get('/psn-accounts/{account_id}/games')
def account_games(account_id: UUID, console_id: UUID, p: Principal = Depends(enrolled_owner)):
    return jsonable(psapp_inventory.games(p, account_id, console_id, owner_scope=True))


@router.post('/psn-accounts/{account_id}/games/refresh')
def refresh_account_games(account_id: UUID, console_id: UUID, p: Principal = Depends(enrolled_owner)):
    prepare_owner_agent(None, p.user_id, account_id=account_id)
    return jsonable(psapp_inventory.games(p, account_id, console_id, refresh=True, owner_scope=True))


@router.post('/psn-accounts/{account_id}/app-link/identify')
def identify_app_link(account_id: UUID, body: psapp_flow.IdentifyIn, p: Principal = Depends(enrolled_owner)):
    prepare_owner_agent(None, p.user_id, account_id=account_id)
    return jsonable(psapp_flow.identify(p, account_id, body, owner_scope=True))


@router.post('/psn-accounts/{account_id}/app-link/confirm')
def confirm_app_link(account_id: UUID, body: psapp_flow.ConfirmIn, p: Principal = Depends(enrolled_owner)):
    prepare_owner_agent(None, p.user_id, account_id=account_id)
    return jsonable(psapp_flow.confirm(p, account_id, body, owner_scope=True))


@router.post('/psn-accounts/{account_id}/app-link/revoke')
def revoke_app_link(account_id: UUID, body: psapp_flow.ProofIn, p: Principal = Depends(enrolled_owner)):
    prepare_owner_agent(None, p.user_id, account_id=account_id)
    return jsonable(psapp_flow.revoke(p, account_id, body, owner_scope=True))


@router.get('/psn-accounts/{account_id}/app-link/state')
def state_app_link(account_id: UUID, action: Literal['link', 'revoke'] = 'link',
                   authorization: str = Header(alias='X-PSApp-Authorization', min_length=20, max_length=128),
                   p: Principal = Depends(enrolled_owner)):
    return jsonable(psapp_flow.status(p, account_id, authorization, action, owner_scope=True))


@router.get('/consoles')
def consoles(p: Principal = Depends(enrolled_owner)):
    with tx() as conn:
        rows = all_(conn, '''
            select c.id, c.code, c.name, c.status, c.is_published, p.code platform_code, c.model, c.location, c.description, c.serial_number,
                   coalesce(c.owner_onboarding_agent_id, cfg.agent_id) agent_id, cfg.psn_account_id,
                   c.owner_requested_psn_account_id, c.owner_review_status review_status, c.owner_review_notes review_notes,
                   c.owner_submitted_at submitted_at, c.owner_reviewed_at reviewed_at, c.owner_approved_at approved_at,
                   c.owner_pending pending
            from consoles c join platforms p on p.id=c.platform_id
            left join console_connection_configs cfg on cfg.console_id=c.id
            where c.owner_user_id=%s and c.deleted_at is null order by c.name
        ''', (p.user_id,))
        for r in rows:
            r['cloud_binding'] = ps5_cloud.cloud_binding_summary(conn, r['id'])
            r.update(agent_state(conn, r['agent_id'], locked=_agent_locked(r['approved_at'], r['review_status'])))
        return jsonable(rows)


class ConsoleIn(BaseModel):
    code: str
    name: str = Field(min_length=2, max_length=60)
    platform_code: Literal['PS4', 'PS5', 'XBOX_SERIES', 'XBOX_ONE', 'SWITCH']
    model: str = Field(default='', max_length=120)
    serial_number: str | None = Field(default=None, max_length=120)
    location: str = Field(default='', max_length=120)
    description: str = Field(default='', max_length=500)
    agent_id: UUID | None = None        # agente da plataforma liberado para proprietários (permite o login PSN já)


def _require_payout_setup(conn, user_id) -> None:
    """Console novo só com o recebimento configurado: Pix sempre; Stripe quando habilitado para a conta."""
    pix = owner_payouts.has_pix_key(conn, user_id)
    items = ['Pix: cadastrado' if pix else 'Pix: falta cadastrar']
    stripe = not stripe_accounts.enabled_for(conn, user_id) or stripe_accounts.account_ready(conn, user_id)
    if not stripe:
        row = one(conn, 'select status from stripe_accounts where user_id=%s', (user_id,))
        items.append('Stripe: pendente' if row and row['status'] == 'restricted' else 'Stripe: falta concluir')
    if not (pix and stripe):
        raise conflict('payout_setup_required', 'Antes de cadastrar o console, configure seu recebimento em '
                       'Configurações de recebimento. ' + '; '.join(items) + '.')


@router.post('/consoles', status_code=201)
def create_console(body: ConsoleIn, p: Principal = Depends(enrolled_owner)):
    if body.platform_code != 'PS5':
        raise unprocessable('platform_not_accepted', 'No momento aceitamos apenas PS5.')
    with tx() as conn:
        _require_payout_setup(conn, p.user_id)
        if body.agent_id:
            _owner_agent(conn, body.agent_id)
    row = admin.register_console(admin.ConsoleIn(**body.model_dump(exclude={'agent_id'})), p.user_id, p.user_id)
    if body.agent_id:
        with tx(p.user_id) as conn:
            conn.execute('update consoles set owner_onboarding_agent_id=%s where id=%s', (body.agent_id, row['id']))
    else:   # 1 agente liberado: associa; nenhum: avisa a equipe. Nunca barra o cadastro.
        prepare_owner_agent(row['id'], p.user_id, required=False)
    return {key: row[key] for key in ('id', 'code', 'name', 'status', 'is_published', 'platform_code')}


def owned_console(conn, console_id: UUID, owner_id: str, *, edit: bool = False, allow_published: bool = False):
    row = one(conn, '''
        select c.id, c.name, c.is_published, c.platform_id, p.code platform_code, c.owner_review_status, c.owner_approved_at,
               c.owner_pending, coalesce(c.owner_requested_psn_account_id, cfg.psn_account_id) requested_account,
               coalesce(c.owner_onboarding_agent_id, cfg.agent_id) agent_id
        from consoles c join console_connection_configs cfg on cfg.console_id=c.id
        join platforms p on p.id=c.platform_id
        where c.id=%s and c.owner_user_id=%s and c.deleted_at is null
    ''' + (' for update of c, cfg' if edit else ''), (console_id, owner_id))
    if not row:
        raise not_found()
    if edit and not allow_published and row['owner_review_status'] == 'submitted':
        raise conflict('under_review', 'Console em análise: aguarde a equipe ou cancele o envio para editar.')
    if edit:
        psapp_flow.guard_console_change(conn, console_id)
    return row


def _changed(conn, row) -> None:
    """Edição num console já aprovado: fica pendente de nova validação (o console segue no ar com o aprovado)."""
    if row['owner_approved_at'] is not None:
        conn.execute("update consoles set owner_review_status='changes_pending' where id=%s", (row['id'],))


class OwnerAccountIn(BaseModel):
    console_id: UUID | None = None
    multiplayer_guest: StrictBool = False
    label: str = Field(min_length=2, max_length=80, pattern=r'^[a-zA-Z0-9_.\- ]+$')


@router.post('/psn-accounts', status_code=201)
def create_account(body: OwnerAccountIn, p: Principal = Depends(enrolled_owner)):
    label = body.label.strip()
    if len(label) < 2:
        raise unprocessable('invalid_label', 'Informe um rótulo com pelo menos dois caracteres.')
    if body.multiplayer_guest:
        with tx() as conn:
            multiplayer.require_access(conn, p.user_id)
    if body.console_id:
        prepare_owner_agent(body.console_id, p.user_id, required=False)
    try:
        with tx(p.user_id) as conn:
            if body.multiplayer_guest:
                multiplayer.require_access(conn, p.user_id)
                if not body.console_id:
                    raise unprocessable('console_required', 'Selecione o PS5 da conta B.')
            console = owned_console(conn, body.console_id, p.user_id) if body.console_id else None
            if console and body.multiplayer_guest and console['platform_code'] != 'PS5':
                raise unprocessable('invalid_platform', 'A conta B exige PS5.')
            if console and console['platform_code'] not in ('PS4', 'PS5'):
                raise unprocessable('invalid_platform', 'Selecione um console PlayStation.')
            agent_id = console['agent_id'] if console else None
            if agent_id:
                psn_accounts._agent(conn, agent_id)
            row = insert(conn, 'psn_accounts', {'label': label, 'agent_id': agent_id,
                                               'owner_user_id': p.user_id, 'created_by': p.user_id,
                                               'multiplayer_guest': body.multiplayer_guest},
                         returning='id, label, status')
            audit_event(conn, 'psn.account_created', 'psn_accounts', row['id'])
            if console and not body.multiplayer_guest:   # já associa ao console escolhido (a equipe aprova o vínculo)
                conn.execute('update consoles set owner_requested_psn_account_id=coalesce(owner_requested_psn_account_id, %s) where id=%s',
                             (row['id'], console['id']))
    except psycopg.errors.UniqueViolation:
        raise conflict('label_taken', 'Já existe uma conta PSN com esse rótulo neste agente.')
    return psn_accounts._public_account(row)


class AccountConsoleIn(BaseModel):
    console_id: UUID


@router.put('/psn-accounts/{account_id}/agent')
def assign_psn_agent(account_id: UUID, body: AccountConsoleIn, p: Principal = Depends(enrolled_owner)):
    prepare_owner_agent(body.console_id, p.user_id, account_id=account_id, required=True)
    try:
        with tx(p.user_id) as conn:
            console = owned_console(conn, body.console_id, p.user_id)
            if console['platform_code'] not in ('PS4', 'PS5'):
                raise unprocessable('invalid_platform', 'Selecione um console PlayStation.')
            account = psn_accounts._account(conn, account_id, lock=True, owner_user_id=p.user_id)
            psn_link_gates.require_not_disabled(conn, account_id)
            if account['agent_id'] is not None:
                if console['agent_id'] and str(account['agent_id']) == str(console['agent_id']):
                    return {'ok': True}      # já herdou o agente do console
                raise conflict('agent_already_set', 'Esta conta PSN já tem um agente definido.')
            if not console['agent_id']:
                raise conflict('agent_required', 'A equipe precisa autorizar o agente deste console.')
            psn_accounts._agent(conn, console['agent_id'])
            conn.execute('update psn_accounts set agent_id=%s where id=%s', (console['agent_id'], account_id))
            audit_event(conn, 'psn.owner_agent_assigned', 'psn_accounts', account_id)
    except psycopg.errors.UniqueViolation:
        raise conflict('label_taken', 'Já existe uma conta PSN com esse rótulo neste agente.')
    return {'ok': True}


@router.post('/psn-accounts/{account_id}/reactivate')
def reactivate_account(account_id: UUID, p: Principal = Depends(enrolled_owner)):
    row = psn_accounts.reactivate_owner_account(account_id, p.user_id)
    return {key: row[key] for key in ('id', 'label', 'status', 'online_id')}


@router.post('/psn-accounts/{account_id}/login/start')
def start_login(account_id: UUID, p: Principal = Depends(enrolled_owner)):
    return psn_accounts.start_account_login(account_id, p.user_id)


@router.post('/psn-accounts/{account_id}/login/finish')
def finish_login(account_id: UUID, body: psn_accounts.FinishLogin, p: Principal = Depends(enrolled_owner)):
    row = psn_accounts.finish_account_login(account_id, body, p.user_id)
    return {key: row.get(key) for key in ('id', 'label', 'status', 'online_id')}


@router.post('/psn-accounts/{account_id}/test')
def test_login(account_id: UUID, p: Principal = Depends(enrolled_owner)):
    return psn_accounts.test_account_login(account_id, p.user_id)


class ConnectionRequestIn(BaseModel):
    psn_account_id: UUID


@router.put('/consoles/{console_id}/connection')
def request_connection(console_id: UUID, body: ConnectionRequestIn, p: Principal = Depends(enrolled_owner)):
    prepare_owner_agent(console_id, p.user_id, account_id=body.psn_account_id, required=False)
    with tx(p.user_id) as conn:
        console = owned_console(conn, console_id, p.user_id, edit=True)
        account = psn_accounts._account(conn, body.psn_account_id, lock=True, owner_user_id=p.user_id)
        if account.get('multiplayer_guest'):
            raise conflict('multiplayer_guest_primary', 'Conta B não pode ser principal.')
        psn_link_gates.require_not_disabled(conn, body.psn_account_id)
        if console['agent_id'] and account['agent_id'] and account['agent_id'] != console['agent_id']:
            raise conflict('account_not_ready', 'Esta conta PSN pertence a outro agente. Use uma conta deste console.')
        previous = one(conn, '''select c.owner_requested_psn_account_id, cfg.psn_account_id from consoles c
                                left join console_connection_configs cfg on cfg.console_id=c.id where c.id=%s''', (console_id,))
        prev_psn = previous['owner_requested_psn_account_id'] or previous['psn_account_id']
        conn.execute('update consoles set owner_requested_psn_account_id=%s where id=%s', (account['id'], console_id))
        psapp_cleanup.release_unused(conn, [previous['owner_requested_psn_account_id']])
        if prev_psn and str(prev_psn) != str(account['id']):
            _changed(conn, console)          # trocar a conta de um console aprovado volta para análise; a 1ª conexão não
            if console['owner_approved_at'] is None:
                _invalidate_connection_tests(conn, console_id)
        audit_event(conn, 'owner.console_psn_requested', 'consoles', console_id,
                    details={'psn_account_id': str(account['id'])})
    return {'status': 'requested'}


@router.get('/consoles/{console_id}/games')
def games(console_id: UUID, p: Principal = Depends(enrolled_owner)):
    inventory = None
    with tx() as conn:
        console = owned_console(conn, console_id, p.user_id)
        restricted = (console['platform_code'] == 'PS5'
                      and psapp_inventory.get_settings(conn).get('psapp_link_enabled') is True)
        selected = psapp_inventory._console_context(conn, console_id) if restricted else None
    if restricted:
        if selected and selected['psn_account_id']:
            inventory = {**psapp_inventory.games(p, selected['psn_account_id'], console_id, owner_scope=True),
                         'psn_account_id': str(selected['psn_account_id'])}
        else:
            inventory = {'result': 'incomplete', 'games': [], 'pending': []}
    with tx() as conn:
        console = owned_console(conn, console_id, p.user_id)
        catalog = inventory['games'] if restricted else all_(conn, '''
            select g.id, g.title from games g join game_platforms gp on gp.game_id=g.id
            where gp.platform_id=%s and g.status='published' and g.deleted_at is null order by g.title
        ''', (console['platform_id'],))
        assignments = all_(conn, '''
            select a.id, a.starts_at, a.ends_at, a.status, g.status game_status,
                   g.title || case when a.status='pending_review' then ' (aguardando validação)' else '' end title
            from console_game_assignments a join games g on g.id=a.game_id
            where a.console_id=%s and a.status in ('active','pending_review') and a.ends_at>%s order by a.starts_at
        ''', (console_id, timeutil.now()))
        drafts = all_(conn, '''
            select g.id, g.title, g.status, r.status revision_status, r.notes revision_notes
            from games g join game_platforms gp on gp.game_id=g.id
            left join owner_game_revisions r on r.game_id=g.id
            where gp.platform_id=%s and g.created_by=%s and g.deleted_at is null
            order by g.title
        ''', (console['platform_id'], p.user_id))
        # Jogo cujos períodos ficaram só em console excluído já não está no catálogo público: não é "vinculado" a nada.
        # Continua como opção de período (o título não pode ser cadastrado de novo).
        orphans = admin._games_only_on_deleted_consoles(conn)
        here = {str(r['game_id']) for r in all_(conn, 'select game_id from game_launch_scripts where console_id=%s', (console_id,))}
        for game in drafts:
            game['only_deleted_console'] = str(game['id']) in orphans and str(game['id']) not in here
    return jsonable({'games': catalog, 'assignments': assignments,
                     'drafts': [g for g in drafts if g['status'] == 'draft'], 'owned_games': drafts,
                     **({'inventory': inventory} if restricted else {})})


class GameWindowIn(BaseModel):
    game_id: UUID
    starts_at: datetime
    ends_at: datetime


@router.post('/consoles/{console_id}/games', status_code=201)
def add_game(console_id: UUID, body: GameWindowIn, p: Principal = Depends(enrolled_owner)):
    return admin.register_assignment(admin.AssignmentIn(console_id=console_id, **body.model_dump()),
                                     p.user_id, p.user_id)


class GameDraftIn(admin.GameIn):
    title: str = Field(min_length=2, max_length=120)
    slug: str = ''
    installed_code: str = Field(default='', max_length=14)   # "Sugerir jogo": código PPSA instalado sem cadastro


def _game_metadata(body: GameDraftIn) -> dict:
    if len(body.title.strip()) < 2:
        raise unprocessable('invalid_title', 'Informe o título do jogo.')
    if (body.slug and not admin.SLUG_RE.fullmatch(body.slug)) or not 10 <= body.min_minutes <= body.max_minutes <= 480:
        raise unprocessable('invalid_game', 'Verifique o slug e o intervalo de duração do jogo.')
    metadata = body.model_dump(include=admin.OWNER_GAME_METADATA)
    if metadata['age_rating'] not in (None, 'L', '10', '12', '14', '16', '18'):
        raise unprocessable('invalid_age_rating', 'Classificação etária inválida.')
    for field in ('cover_url', 'banner_url', 'trailer_url'):
        value = metadata[field]
        if value and (len(value) > 500 or not value.lower().startswith(('https://', 'http://'))):
            raise unprocessable('invalid_media_url', 'Informe URLs de mídia HTTP ou HTTPS.')
    return metadata


def _owned_game(conn, console, game_id, owner_id):
    game = one(conn, '''select g.* from games g where g.id=%s and g.created_by=%s and g.deleted_at is null
                       and exists (select 1 from game_platforms gp where gp.game_id=g.id and gp.platform_id=%s)
                       for update''', (game_id, owner_id, console['platform_id']))
    if not game:
        raise not_found('Só é possível editar jogos cadastrados por você nesta plataforma.')
    return game


@router.get('/consoles/{console_id}/game-drafts/{game_id}')
def owner_game_detail(console_id: UUID, game_id: UUID, p: Principal = Depends(enrolled_owner)):
    with tx() as conn:
        console = owned_console(conn, console_id, p.user_id)
        game = _owned_game(conn, console, game_id, p.user_id)
        r = one(conn, 'select * from owner_game_revisions where game_id=%s and owner_user_id=%s', (game_id, p.user_id))
        current = admin._owner_game_snapshot(conn, game)
        editable = r['after_data'] if r and r['status'] in ('pending', 'rejected') else current
        return jsonable({'current': current, 'editable': editable, 'revision': r})


@router.patch('/consoles/{console_id}/game-drafts/{game_id}')
def edit_owner_game(console_id: UUID, game_id: UUID, body: GameDraftIn, p: Principal = Depends(enrolled_owner)):
    with tx(p.user_id) as conn:
        console = owned_console(conn, console_id, p.user_id, edit=True)
        game = _owned_game(conn, console, game_id, p.user_id)
        admin._check_owner_game_exclusive(conn, game_id, console_id)
        before = admin._owner_game_snapshot(conn, game)
        previous = one(conn, 'select * from owner_game_revisions where game_id=%s for update', (game_id,))
        base = previous['after_data'] if previous and previous['status'] in ('pending', 'rejected') else before
        merged = {**base, **body.model_dump(exclude_unset=True)}
        try:
            validated = GameDraftIn(**merged)
        except ValidationError:
            raise unprocessable('invalid_game', 'Verifique os dados do formulário do jogo.')
        metadata = _game_metadata(validated)
        if (body.title.strip() != game['title'] or ('slug' in body.model_fields_set and body.slug != game['slug'])
                or ('platform_codes' in body.model_fields_set and sorted(body.platform_codes) != before['platform_codes'])
                or before['platform_codes'] != [console['platform_code']]):
            raise conflict('game_identity_locked', 'Título, slug e plataforma não podem mudar. Cadastre outro jogo para outra identidade.')
        if game['status'] not in ('draft', 'published', 'unpublished'):
            raise conflict('game_unavailable', 'Este jogo não pode ser editado.')
        after = {**before, **jsonable(metadata), 'genres': sorted({g.strip() for g in body.genres[:30] if g.strip()})
                 if 'genres' in body.model_fields_set else base['genres']}
        if game['status'] == 'published':
            revision = uuid4()
            conn.execute('''insert into owner_game_revisions(game_id, console_id, owner_user_id, revision_id, status, before_data, after_data)
                            values (%s,%s,%s,%s,'pending',%s,%s) on conflict (game_id) do update set
                            console_id=excluded.console_id, owner_user_id=excluded.owner_user_id, revision_id=excluded.revision_id,
                            status='pending', before_data=excluded.before_data, after_data=excluded.after_data,
                            notes='', reviewed_at=null, reviewed_by=null,
                            -- reeditar proposta ainda pendente não é um novo envio (card 501: não avisar de novo)
                            submitted_at=case when owner_game_revisions.status='pending'
                                              then owner_game_revisions.submitted_at else %s end''',
                         (game_id, console_id, p.user_id, revision, Jsonb(before), Jsonb(after), timeutil.now()))
            from ..services.preparation import notify_staff
            notify_staff(conn, 'staff_incident', {'incidente': 'Alteração de jogo para conferir', 'detalhe': game['title']},
                         dedupe=f'owner_game_edit:{revision}', link='/admin/aprovacoes')
            result = {'status': 'pending', 'revision_id': str(revision)}
        else:
            if previous:
                conn.execute('delete from owner_game_revisions where game_id=%s', (game_id,))
            admin._patch(conn, 'games', game_id, {**metadata, 'status': 'draft', 'updated_by': p.user_id},
                         admin.OWNER_GAME_METADATA | {'status', 'updated_by'})
            admin._set_game_relations(conn, game_id, None, after['genres'])
            _changed(conn, console)
            result = {'status': 'draft'}
        audit_event(conn, 'owner.game_edited', 'games', game_id,
                    details={'before': before, 'after': after, **result})
        return result


@router.get('/games/title-metadata')
def owner_title_metadata(
    title: str | None = Query(None, max_length=200),
    name: str | None = Query(None, max_length=200),
    external_id: str | None = Query(None, max_length=200),
    code: str | None = Query(None, max_length=20),
    source: str | None = Query(None, max_length=20),
    platform: str | None = Query(None, max_length=20),
    p: Principal = Depends(enrolled_owner),
):
    return admin.resolve_title_metadata(
        user_id=p.user_id,
        title=title,
        name=name,
        external_id=external_id,
        code=code,
        source=source,
        platform=platform,
    )


@router.post('/consoles/{console_id}/game-drafts', status_code=201)
def create_game_draft(console_id: UUID, body: GameDraftIn, p: Principal = Depends(enrolled_owner)):
    title = body.title.strip()
    metadata = _game_metadata(body)
    with tx(p.user_id) as conn:
        console = owned_console(conn, console_id, p.user_id, edit=True)
        platform = one(conn, 'select code from platforms where id=%s', (console['platform_id'],))
        conn.execute('select pg_advisory_xact_lock(hashtext(%s))', (platform['code'] + ':' + title.lower(),))
        existing = one(conn, '''
            select g.id, g.title, g.status from games g join game_platforms gp on gp.game_id=g.id
            where gp.platform_id=%s and lower(g.title)=lower(%s) and g.deleted_at is null and g.created_by=%s
        ''', (console['platform_id'], title, p.user_id))
        if existing:
            # Card 511: "Sugerir jogo" (com o código instalado) reaproveita o jogo do próprio dono neste console.
            # A detecção e a aprovação deste console continuam obrigatórias.
            if not body.installed_code or existing['status'] not in ('draft', 'published'):
                raise conflict('game_exists', 'Você já cadastrou um jogo com esse título para a plataforma.')
            psapp_inventory.register_installed_game(conn, p, console_id, body.installed_code, game_id=existing['id'])
            _changed(conn, console)
            return jsonable(existing)
        slug = body.slug or 'proprietario-' + security.new_token(12).lower().replace('_', '-')
        try:
            row = insert(conn, 'games', {**metadata, 'title': title, 'slug': slug, 'status': 'draft',
                                         'created_by': p.user_id, 'updated_by': p.user_id},
                         returning='id, title, status')
        except psycopg.errors.UniqueViolation:
            raise conflict('slug_taken', 'Já existe um jogo com este slug.')
        admin._set_game_relations(conn, row['id'], [platform['code']], body.genres[:30])
        if body.installed_code:
            psapp_inventory.register_installed_game(conn, p, console_id, body.installed_code, game_id=row['id'])
        _changed(conn, console)
        audit_event(conn, 'owner.game_draft_created', 'games', row['id'])
    return jsonable(row)


class RateIn(BaseModel):
    min_minutes: int = Field(ge=10, le=480)
    max_minutes: int = Field(ge=1, le=480)
    rate_unit: Literal['minute', 'hour']
    rate_cents: int = Field(ge=1, le=1_000_000)


@router.get('/consoles/{console_id}/availability')
def availability(console_id: UUID, p: Principal = Depends(enrolled_owner)):
    with tx() as conn:
        owned_console(conn, console_id, p.user_id)
        return one(conn, '''
            select min_minutes, max_minutes, rate_unit, rate_cents, paused
            from owner_console_rates where console_id=%s
        ''', (console_id,))


@router.put('/consoles/{console_id}/availability')
def save_availability(console_id: UUID, body: RateIn, p: Principal = Depends(enrolled_owner)):
    if body.min_minutes > body.max_minutes:
        raise unprocessable('invalid_duration', 'A duração máxima precisa ser maior ou igual à mínima.')
    with tx(p.user_id) as conn:
        row = owned_console(conn, console_id, p.user_id, edit=True)
        if row['owner_approved_at'] is not None:
            # Console aprovado: a nova tarifa só vale depois que a equipe validar.
            conn.execute('''update consoles set owner_review_status='changes_pending',
                            owner_pending = owner_pending || jsonb_build_object('rate', %s::jsonb) where id=%s''',
                         (json.dumps(body.model_dump()), console_id))
            audit_event(conn, 'owner.console_rate_change_requested', 'consoles', console_id)
            return {**body.model_dump(), 'pending': True}
        conn.execute('''
            insert into owner_console_rates(console_id, min_minutes, max_minutes, rate_unit, rate_cents)
            values (%s,%s,%s,%s,%s)
            on conflict (console_id) do update set min_minutes=excluded.min_minutes,
              max_minutes=excluded.max_minutes, rate_unit=excluded.rate_unit, rate_cents=excluded.rate_cents
        ''', (console_id, body.min_minutes, body.max_minutes, body.rate_unit, body.rate_cents))
        audit_event(conn, 'owner.console_rate_changed', 'consoles', console_id)
    return body.model_dump()


class PauseAvailabilityIn(BaseModel):
    paused: StrictBool


@router.patch('/consoles/{console_id}/availability')
def pause_availability(console_id: UUID, body: PauseAvailabilityIn, p: Principal = Depends(invited_owner)):
    with tx(p.user_id) as conn:
        plan = owner_terms.rollout(owner_terms.get_settings(conn), timeutil.now())
        if not (body.paused and plan and plan['active']):
            policy = current_terms(conn)
            if not one(conn, "select 1 from policy_acceptances where user_id=%s and policy_id=%s and context='owner_enrollment'",
                       (p.user_id, policy['id'])):
                raise owner_terms.acceptance_required()
        owned_console(conn, console_id, p.user_id, edit=True, allow_published=True)
        if not conn.execute('update owner_console_rates set paused=%s where console_id=%s',
                            (body.paused, console_id)).rowcount:
            raise not_found()
        audit_event(conn, 'owner.console_availability_paused' if body.paused else 'owner.console_availability_resumed',
                    'consoles', console_id)
    return body.model_dump()


@router.delete('/consoles/{console_id}/availability')
def delete_availability(console_id: UUID, body: DeleteIn, p: Principal = Depends(enrolled_owner)):
    with tx(p.user_id) as conn:
        row = owned_console(conn, console_id, p.user_id, edit=True)
        if row['owner_approved_at'] is not None:
            raise conflict('approved_console', 'Console aprovado: pause a disponibilidade ou envie uma nova tarifa para análise.')
        if not conn.execute('delete from owner_console_rates where console_id=%s', (console_id,)).rowcount:
            raise not_found()
        audit_event(conn, 'owner.console_availability_deleted', 'consoles', console_id, reason=body.reason)
    return {'ok': True}


@router.get('/dashboard')
def dashboard(p: Principal = Depends(enrolled_owner)):
    with tx() as conn:
        totals = one(conn, '''
            select count(*) sessions, count(*) filter (where r.player_count=1) solo_sessions,
                   count(*) filter (where r.player_count=2) multiplayer_sessions,
                   count(*) filter (where r.player_count=2 and s.guest_joined_at is not null) multiplayer_used,
                   coalesce(sum(s.seconds_used),0) seconds_used,
                   coalesce(sum(r.minutes),0) rented_minutes
            from game_sessions s join reservations r on r.id=s.reservation_id
            where r.owner_user_id=%s and s.status='ended' and s.first_connected_at is not null
        ''', (p.user_id,))
        history = all_(conn, '''
            select s.id, s.ended_at, s.seconds_used, s.guest_joined_at, r.player_count, c.name
            from game_sessions s join consoles c on c.id=s.console_id
            join reservations r on r.id=s.reservation_id
            where r.owner_user_id=%s and s.status='ended' and s.first_connected_at is not null
            order by s.ended_at desc limit 30
        ''', (p.user_id,))
        earnings = one(conn, f'''
            select coalesce(sum(owner_cents) filter (where status='paid'),0) paid_cents,
                   coalesce(sum(owner_cents) filter (where status in ('eligible','held')),0) pending_cents
            from owner_settlements st where owner_user_id=%s and not {TEST_ONLY_SETTLEMENT}
        ''', (p.user_id,))
    return jsonable({'totals': {**totals, **earnings}, 'history': history})


@router.get('/refund-sales')
def refund_sales(p: Principal = Depends(enrolled_owner)):
    with tx() as conn:
        return jsonable(refund_receipts.for_owner(conn, p.user_id))


@router.get('/retained')
def retained(p: Principal = Depends(enrolled_owner)):
    with tx() as conn:
        return jsonable(retained_values.view(conn, 'owner', p.user_id))


@router.get('/settlements')
def settlements(limit: int = 30, offset: int = 0, p: Principal = Depends(enrolled_owner)):
    with tx() as conn:
        rows = all_(conn, f'''
            select id, session_id, base_cents,
                   case when status='rejected' then 0 else owner_cents end owner_cents,
                   status, updated_at
            from owner_settlements st where owner_user_id=%s and not {TEST_ONLY_SETTLEMENT}
            order by updated_at desc, id limit %s offset %s
        ''', (p.user_id, max(1, min(limit, 100)), max(0, offset)))
    for row in rows:
        row['status_message'] = owner_status_message(row['status'])
    return jsonable(rows)


@router.get('/settlements/{settlement_id}')
def settlement(settlement_id: UUID, p: Principal = Depends(enrolled_owner)):
    with tx() as conn:
        row = one(conn, f'''
            select id, session_id, base_cents, owner_share_bps,
                   case when status='rejected' then 0 else owner_cents end owner_cents,
                   status, updated_at
            from owner_settlements st where id=%s and owner_user_id=%s and not {TEST_ONLY_SETTLEMENT}
        ''', (settlement_id, p.user_id))
    if not row:
        raise not_found()
    row['status_message'] = owner_status_message(row['status'])
    return jsonable(row)


_PIX_UUID_RE = re.compile(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')
_PIX_EMAIL_RE = re.compile(r'^[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$')
_PIX_PHONE_CHARS_RE = re.compile(r'^\+[\d\s()-]+$')
_PIX_PHONE_NORM_RE = re.compile(r'^\+55\d{10,11}$')
_PIX_CPF_CHARS_RE = re.compile(r'^\d[\d.\-\s]*\d$')
_PIX_CNPJ_CHARS_RE = re.compile(r'^\d[\d.\-/\s]*\d$')
_PIX_DDDS = {11, 12, 13, 14, 15, 16, 17, 18, 19, 21, 22, 24, 27, 28, 31, 32, 33, 34, 35, 37, 38,
             41, 42, 43, 44, 45, 46, 47, 48, 49, 51, 53, 54, 55, 61, 62, 63, 64, 65, 66, 67, 68, 69,
             71, 73, 74, 75, 77, 79, 81, 82, 83, 84, 85, 86, 87, 88, 89, 91, 92, 93, 94, 95, 96, 97, 98, 99}


def _pix_document_ok(digits: str) -> bool:
    if not digits.isascii() or len(set(digits)) == 1:
        return False
    weights = ([10, 9, 8, 7, 6, 5, 4, 3, 2] if len(digits) == 11
               else [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2])
    base = digits[:-2]
    for current_weights in (weights, [weights[0] + 1, *weights]):
        remainder = sum(int(digit) * weight for digit, weight in zip(base, current_weights)) % 11
        base += str(0 if remainder < 2 else 11 - remainder)
    return base == digits


def _pix_key_ok(key: str | None, key_type: str | None = None) -> str | None:
    """Valida e normaliza uma chave PIX (CPF, CNPJ, e-mail, telefone +55 ou UUID)."""
    raw = (key or '').strip()
    if not raw:
        return None
    inferred = ('evp' if _PIX_UUID_RE.fullmatch(raw) else 'email' if '@' in raw else
                'phone' if raw.startswith('+') else 'cpf' if len(re.sub(r'\D', '', raw)) == 11 else 'cnpj')
    if key_type is not None and key_type != inferred:
        return None
    if _PIX_UUID_RE.fullmatch(raw):
        return raw.lower()
    if '@' in raw:
        return raw.lower() if _PIX_EMAIL_RE.fullmatch(raw) else None
    if raw.startswith('+'):
        if not _PIX_PHONE_CHARS_RE.fullmatch(raw):
            return None
        phone = re.sub(r'[\s()-]', '', raw)
        if not phone.isascii() or not _PIX_PHONE_NORM_RE.fullmatch(phone) or int(phone[3:5]) not in _PIX_DDDS:
            return None
        subscriber = phone[5:]
        return phone if re.fullmatch(r'(?:9[0-9]{8}|[2-5][0-9]{7})', subscriber) else None
    digits = re.sub(r'\D', '', raw)
    if len(digits) == 11 and _PIX_CPF_CHARS_RE.fullmatch(raw) and _pix_document_ok(digits):
        return digits
    if len(digits) == 14 and _PIX_CNPJ_CHARS_RE.fullmatch(raw) and _pix_document_ok(digits):
        return digits
    return None


class PayoutIn(BaseModel):
    kind: str = Field(default='pix', max_length=16)
    pix_key: str | None = Field(default=None, max_length=140)
    pix_key_type: Literal['cpf', 'cnpj', 'email', 'phone', 'evp'] | None = None
    current_password: str = Field(default='', max_length=128)
    confirmation_code: str = Field(default='', max_length=128)


_PAYOUT_TOKEN_PREFIX = 'payout-destination:'


def _payout_code_hash(user_id: str, email: str, code: str) -> str:
    # Namespace não hexadecimal: nenhum código desta ação pode ser usado no reset de senha
    # (que procura sha256), nem vice-versa. E-mail também vincula a prova ao destinatário.
    return _PAYOUT_TOKEN_PREFIX + security.hmac_hex('payout-destination', str(user_id), email, code)


@router.post('/payout-destination/confirmation')
def request_payout_confirmation(p: Principal = Depends(enrolled_owner)):
    security.rate_limit(f'payout-code-send:{p.user_id}', 3, 900)
    with tx(p.user_id) as conn:
        user = one(conn, 'select password_hash, email from users where id=%s for update', (p.user_id,))
        if not user or user['password_hash']:
            raise forbidden('Confirme sua senha atual para alterar o destino do repasse.', code='password_required')
        now = timeutil.now()
        conn.execute('''update password_reset_tokens set invalidated_at=%s where user_id=%s
                        and token_hash like %s and used_at is null and invalidated_at is null''',
                     (now, p.user_id, _PAYOUT_TOKEN_PREFIX + '%'))
        code = security.new_numeric_code(8)
        token = insert(conn, 'password_reset_tokens', {
            'user_id': p.user_id, 'token_hash': _payout_code_hash(p.user_id, user['email'], code),
            'expires_at': now + timedelta(minutes=5),
        })
        notifications.notify(conn, str(p.user_id), 'payout_destination_confirmation',
                             {'codigo': code, 'validade': '5 minutos'},
                             dedupe=f"payout-code:{token['id']}", in_app=False)
    notifications.process_deliveries(limit=5)
    return {'message': 'Enviamos um código de confirmação para seu e-mail.'}


@router.get('/payout-destination')
def payout_destination(p: Principal = Depends(enrolled_owner)):
    with tx() as conn:
        return jsonable(one(conn, '''
            select kind, masked, updated_at from owner_payout_destinations where user_id=%s
        ''', (p.user_id,)))


@router.put('/payout-destination')
def save_payout_destination(body: PayoutIn, p: Principal = Depends(enrolled_owner)):
    if body.kind != 'pix':
        raise unprocessable(
            'pix_only',
            'Os repasses são feitos apenas por Pix. Cadastre uma chave Pix em Configurações de recebimento.',
        )
    key = _pix_key_ok(body.pix_key, body.pix_key_type)
    if not key:
        raise unprocessable(
            'invalid_pix_key',
            'Informe uma chave PIX válida (CPF, CNPJ, e-mail, telefone ou chave aleatória).',
        )
    fields = {'pix_key': key}
    masked = f'••••{key[-2:]}'
    security.rate_limit(f'payout-identity:{p.user_id}', 5, 900)
    with tx(p.user_id) as conn:
        user = one(conn, 'select password_hash, email from users where id=%s for update', (p.user_id,))
        if not user:
            raise forbidden()
        pw_hash = user['password_hash']
        if pw_hash and (not body.current_password or not security.verify_password(pw_hash, body.current_password)):
            raise forbidden('Confirme sua senha atual para alterar o destino do repasse.', code='invalid_password')
        if not pw_hash:
            token = one(conn, '''select * from password_reset_tokens where user_id=%s and token_hash=%s
                                 and used_at is null and invalidated_at is null and expires_at > %s for update''',
                        (p.user_id, _payout_code_hash(p.user_id, user['email'], body.confirmation_code), timeutil.now()))
            if not body.confirmation_code or not token:
                raise forbidden('Confirme o código enviado ao seu e-mail para alterar o repasse.', code='invalid_confirmation')
            conn.execute('update password_reset_tokens set used_at=%s where id=%s', (timeutil.now(), token['id']))
        row = one(conn, '''
            insert into owner_payout_destinations(user_id, kind, destination_enc, masked)
            values (%s,%s,%s,%s)
            on conflict (user_id) do update set kind=excluded.kind,
              destination_enc=excluded.destination_enc, masked=excluded.masked, updated_at=now()
            returning id, kind, masked, updated_at
        ''', (p.user_id, body.kind, security.encrypt(json.dumps(fields)), masked))
        audit_event(conn, 'owner.payout_destination_changed', 'owner_payout_destinations', row['id'],
                    details={'kind': body.kind})
        now = timeutil.now()
        notifications.notify(
            conn, str(p.user_id), 'payout_destination_changed',
            {'quando': timeutil.fmt(now), 'tipo': body.kind, 'destino': masked},
            dedupe=f"payout-dest:{uuid4()}", in_app=True,
        )
    return jsonable({key: row[key] for key in ('kind', 'masked', 'updated_at')})


@router.get('/payouts')
def my_payouts(p: Principal = Depends(enrolled_owner)):
    with tx() as conn:
        rows = all_(conn, f'''
            select po.id, po.amount_cents, po.status, po.destination_masked, po.scheduled_for, po.paid_at, po.proof_url,
                   st.owner_share_bps, st.base_cents, g.title game, {TEST_ONLY_SETTLEMENT} is_test
            from owner_payouts po join owner_settlements st on st.id=po.settlement_id
            join reservations r on r.id=st.reservation_id join games g on g.id=r.game_id
            where po.owner_user_id=%s and st.status<>'rejected' and not {owner_payouts.hidden_test('po.owner_user_id')}
            order by po.created_at desc limit 100''', (p.user_id,))
        receipts = owner_payouts.streamer_test_receipts(conn, p.user_id)
        if receipts:  # junta por data para o recibo de teste não cair no fim da lista
            rows = sorted(rows + receipts, key=lambda r: r['scheduled_for'], reverse=True)
        return jsonable(rows)


# ------------------------------------------------------------------ validação pela equipe
def _checklist(conn, console_id, *, require_psn_login: bool = True) -> list[str]:
    """O que falta para enviar o console para análise."""
    return list(_setup_issues(conn, console_id, require_psn_login=require_psn_login).values())


def _setup_issues(conn, console_id, *, require_psn_login: bool = True) -> dict[str, str]:
    c = one(conn, '''select c.*, p.code platform_code, cfg.psn_account_id from consoles c join platforms p on p.id=c.platform_id
                     left join console_connection_configs cfg on cfg.console_id=c.id where c.id=%s''', (console_id,))
    missing = {}
    conn_cfg = (c['owner_pending'] or {}).get('connection')
    cfg_method = one(conn, 'select method from console_connection_configs where console_id=%s', (console_id,))
    if not conn_cfg and (not cfg_method or cfg_method['method'] == 'unconfigured'):
        missing['connection'] = 'Configure a conexão e a transmissão do console.'
    if c['platform_code'] in ('PS4', 'PS5'):
        psn_id = c['owner_requested_psn_account_id'] or c['psn_account_id']
        if not psn_id:
            missing['psn'] = 'Cadastre a conta PSN e associe ao console.'
        elif one(conn, "select 1 from psn_accounts where id=%s and status='disabled'", (psn_id,)):
            missing['psn'] = psn_link_gates.DISABLED_MESSAGE
        elif require_psn_login and not one(conn, "select 1 from psn_accounts where id=%s and status='linked'", (psn_id,)):
            missing['psn'] = 'Conclua o login Sony em Contas PSN.'
        elif require_psn_login and not one(conn, 'select 1 from psn_accounts where id=%s and sony_tested_at is not null', (psn_id,)):
            missing['psn'] = 'Teste o login Sony em Contas PSN antes de enviar.'
        elif require_psn_login:
            gates = step2_state(conn, console_id)
            if not gates['psapp_linked']:
                missing['psapp'] = 'Vincule o PlayStation App à conta PSN.'
            elif not gates['ps5_selected']:
                # PRs 485/492: o envio exige o console escolhido (não basta ter consultado).
                missing['ps5'] = 'Consulte o PS5 e escolha o console.'
            if not gates['profile_filled'] and _profile_required(conn, console_id):
                missing['profile'] = 'Preencha o Perfil do console com a conta PSN escolhida.'
    if not one(conn, 'select 1 from owner_console_rates where console_id=%s', (console_id,)) and not (c['owner_pending'] or {}).get('rate'):
        missing['rate'] = 'Defina a tarifa e a duração das sessões.'
    if not one(conn, """select 1 from console_game_assignments a join games g on g.id=a.game_id
                        where a.console_id=%s and a.status in ('active','pending_review')
                        and a.ends_at > %s and g.deleted_at is null""", (console_id, timeutil.now())):
        missing['games'] = 'Cadastre pelo menos um jogo com período de disponibilidade.'
    return missing


def _psapp_active(conn, account_id) -> bool:
    return bool(one(conn, "select 1 from psapp_links where psn_account_id=%s and state='active' and not cleanup_pending", (account_id,)))


def _profile_filled(conn, console_id, acc_id) -> bool:
    """Perfil do console (card 387): proposta vigente (ainda não recusada) para a conta escolhida."""
    return bool(acc_id and one(conn, """select 1 from console_profiles cp join consoles c on c.physical_device_id=cp.physical_device_id
                     where c.id=%s and cp.is_current and cp.profile_kind='padrao' and cp.psn_account_id=%s
                       and cp.state not in ('recusado','retirado')""", (console_id, acc_id)))


def _profile_required(conn, console_id) -> bool:
    """Política do perfil (card 387): só exige perfil no envio quando o aparelho tem a exigência ligada e vigente."""
    d = one(conn, '''select d.* from physical_console_devices d join consoles c on c.physical_device_id=d.id where c.id=%s''', (console_id,))
    return bool(d and profile_policy.requirement_enforced(d, timeutil.now()))


def step2_state(conn, console_id) -> dict:
    """Bloqueios da etapa 2 calculados no servidor (fonte única da tela e do envio). Só controlam avanço/envio:
    nunca impedem salvar rascunho. 'Testar' e 'perfil' dependem de dados novos (fases 1B/2) e não entram aqui."""
    c = one(conn, '''select c.owner_requested_psn_account_id, c.owner_pending, p.code platform_code, cfg.psn_account_id,
                     cfg.ps5_selection_id, c.owner_ps5_selection_id
                     from consoles c join platforms p on p.id=c.platform_id
                     left join console_connection_configs cfg on cfg.console_id=c.id where c.id=%s''', (console_id,))
    acc_id = c['owner_requested_psn_account_id'] or c['psn_account_id']
    account = one(conn, 'select status from psn_accounts where id=%s', (acc_id,)) if acc_id else None
    sony = bool(account and account['status'] == 'linked')
    tested = bool(sony and one(conn, 'select 1 from psn_accounts where id=%s and sony_tested_at is not null', (acc_id,)))
    if psapp_inventory.get_settings(conn).get('psapp_link_enabled') is True and c['platform_code'] == 'PS5':
        app = bool(acc_id and _psapp_active(conn, acc_id))
        # Consulta PS5 do vínculo (card 387) ou console já escolhido numa consulta anterior.
        selected = bool(c['ps5_selection_id'] or c['owner_ps5_selection_id'] or ((c['owner_pending'] or {}).get('connection') or {}).get('ps5_selection_id'))
        # Assistente: consulta válida OU console já escolhido. O envio exige a escolha (ps5_selected), não só a consulta.
        queried = selected or bool(acc_id and psn_link_gates.ps5_query_ok(conn, acc_id))
    else:
        app, queried, selected = True, True, True      # recurso desligado / PS4: não aplicável
    profile = _profile_filled(conn, console_id, acc_id)
    profile_required = _profile_required(conn, console_id)     # mesma política do envio (_setup_issues)
    state = {'account_selected': bool(acc_id), 'sony_linked': sony, 'sony_tested': tested,
             'psapp_linked': app and tested, 'ps5_queried': queried and app and tested}
    if profile_required:
        state['profile_filled'] = profile
    return {**state, 'profile_filled': profile, 'profile_required': profile_required,
            'ps5_selected': selected and app and tested, 'can_continue': all(state.values())}


def _is_connection_validated(conn, console_id) -> bool:
    validated = one(conn, '''select cfg.validated_at from console_connection_configs cfg
                            join consoles c on c.id=cfg.console_id
                            join physical_console_devices d on d.id=c.physical_device_id
                            where cfg.console_id=%s and (not public.profile_requirement_enforced(d.id,clock_timestamp()) or cfg.profile_version=d.profile_version)''', (console_id,))
    return bool(validated and validated['validated_at'])


def require_connection_tested(conn, console_id) -> None:
    if not _is_connection_validated(conn, console_id):
        raise conflict('not_validated', 'Conclua e aprove o teste de conexão do console (aba Teste de conexão com o console) antes de continuar.')


def _invalidate_connection_tests(conn, console_id) -> None:
    """Invalida o teste de conexão anterior quando a configuração de conexão muda."""
    conn.execute('''update console_connection_configs
                    set video_validated_at=null, audio_validated_at=null, control_validated_at=null,
                        heartbeat_validated_at=null, validated_at=null, validated_by=null, version=version+1
                    where console_id=%s''', (console_id,))


@router.get('/consoles/{console_id}/review')
def review_state(console_id: UUID, p: Principal = Depends(enrolled_owner)):
    with tx() as conn:
        row = owned_console(conn, console_id, p.user_id)
        c = one(conn, '''select owner_review_status status, owner_review_notes notes, owner_submitted_at submitted_at,
                         owner_reviewed_at reviewed_at, owner_approved_at approved_at, owner_pending pending, is_published
                         from consoles where id=%s''', (console_id,))
        pending_windows = all_(conn, """select a.id, g.title, a.starts_at, a.ends_at from console_game_assignments a
                                       join games g on g.id=a.game_id where a.console_id=%s and a.status='pending_review'
                                         and a.ends_at>%s and g.deleted_at is null
                                       order by a.starts_at""", (console_id, timeutil.now()))
        issues = _setup_issues(conn, console_id)
        hours_saved = ('hours' in c['pending'] or bool(c['pending'].get('availability_saved'))
                       or bool(one(conn, 'select 1 from console_operating_hours where console_id=%s', (console_id,))))
        tests_validated = _is_connection_validated(conn, console_id)
        net = one(conn, '''select network_download_mbps download_mbps, network_upload_mbps upload_mbps, network_latency_ms latency_ms,
                           network_tested_at tested_at from consoles where id=%s''', (console_id,))
        detections = one(conn, '''select count(*) filter (where s.detection_approved_at is null and (s.title_id is null or s.detected_at is null)) missing,
                                         count(*) filter (where s.detected_at is not null and s.detection_approved_at is null and s.detection_submitted_at is not null) submitted,
                                         count(*) filter (where s.detected_at is not null and s.detection_approved_at is null and s.detection_submitted_at is null) unsent,
                                         count(*) filter (where s.detection_approved_at is not null) approved, count(*) total
                                  from (select distinct a.game_id from console_game_assignments a join games g on g.id=a.game_id
                                        where a.console_id=%s and a.status in ('active','pending_review') and a.ends_at>%s
                                          and g.deleted_at is null) a
                                  left join game_launch_scripts s on s.console_id=%s and s.game_id=a.game_id''',
                         (console_id, timeutil.now(), console_id))
        network = {**net, 'min_download_mbps': NETWORK_MIN_DOWNLOAD_MBPS, 'min_upload_mbps': NETWORK_MIN_UPLOAD_MBPS,
                   'passed': network_ok({'network_tested_at': net['tested_at'], 'network_download_mbps': net['download_mbps'],
                                         'network_upload_mbps': net['upload_mbps']}),
                   'expired': network_test_expired({'network_tested_at': net['tested_at']}),
                   'max_age_days': OWNER_NETWORK_TEST_MAX_AGE_DAYS}
        return jsonable({**c, 'in_use': bool(c['is_published']) and _console_in_use(conn, console_id),
                         'missing': list(issues.values()), 'pending_windows': pending_windows,
                         'network': network, 'detections': detections,
                         'publication_games': game_offerings.publication_games(conn, console_id, owner=True),
                         'tests_validated': tests_validated,
                         'setup': {'connection': 'connection' not in issues, 'psn': 'psn' not in issues,
                                   'games': 'games' not in issues, 'price': 'rate' not in issues, 'availability': hours_saved},
                         'agent_linked': bool(row['agent_id']), **agent_state(conn, row['agent_id'], locked=_agent_locked(row['owner_approved_at'], row['owner_review_status'])),
                         'step2': step2_state(conn, console_id)})


@router.post('/consoles/{console_id}/submit')
@multiplayer.translate_conflicts
def submit_review(console_id: UUID, p: Principal = Depends(enrolled_owner)):
    with tx(p.user_id) as conn:
        owned_console(conn, console_id, p.user_id)
        before = one(conn, 'select guest_psn_account_id from consoles where id=%s', (console_id,))
        if before['guest_psn_account_id']:
            one(conn, 'select id from psn_accounts where id=%s for update', (before['guest_psn_account_id'],))
        row = owned_console(conn, console_id, p.user_id, edit=True)
        state = one(conn, 'select multiplayer_sale_enabled, guest_psn_account_id from consoles where id=%s', (console_id,))
        if state['guest_psn_account_id'] != before['guest_psn_account_id']:
            raise conflict('multiplayer_conflict', 'O vínculo mudou. Atualize e tente novamente.')
        if state['multiplayer_sale_enabled']:
            multiplayer.validate_guest(conn, console_id, state['guest_psn_account_id'])
        missing = _checklist(conn, console_id)
        if missing:
            raise unprocessable('incomplete', 'Complete o cadastro antes de enviar: ' + ' '.join(missing))
        if row['owner_review_status'] == 'approved':
            raise conflict('nothing_to_review', 'Nenhuma alteração pendente para enviar.')
        conn.execute("update consoles set owner_review_status='submitted', owner_submitted_at=%s where id=%s",
                     (timeutil.now(), console_id))
        audit_event(conn, 'owner.console_submitted', 'consoles', console_id)
        from ..services.preparation import notify_staff
        kind = 'alterações de um console já aprovado' if row['owner_approved_at'] else 'um novo console'
        notify_staff(conn, 'staff_incident', {'incidente': f'Proprietário enviou {kind} para análise',
                                              'detalhe': f"Console {row['name']}: valide os dados, vincule o agente e aprove ou recuse"},
                     dedupe=f'owner_submit:{console_id}:{int(timeutil.now().timestamp())}', link='/admin/aprovacoes')
    return {'status': 'submitted'}


@router.post('/consoles/{console_id}/withdraw')
def withdraw_review(console_id: UUID, p: Principal = Depends(enrolled_owner)):
    with tx(p.user_id) as conn:
        row = owned_console(conn, console_id, p.user_id, allow_published=True)
        if row['owner_review_status'] != 'submitted':
            raise conflict('not_submitted', 'Este console não está em análise.')
        back = 'changes_pending' if row['owner_approved_at'] else 'draft'
        conn.execute('update consoles set owner_review_status=%s where id=%s', (back, console_id))
    return {'status': back}


@router.post('/consoles/{console_id}/publish')
def owner_publish(console_id: UUID, p: Principal = Depends(enrolled_owner)):
    from app.services import stripe_readiness, owner_terms
    stripe_token = stripe_readiness.prepare(p.user_id)
    with tx() as conn:
        owner_terms.lock(conn)
        row = owned_console(conn, console_id, p.user_id, edit=True, allow_published=True)
        if row['owner_approved_at'] is None:
            raise conflict('not_approved', 'A equipe precisa validar o console e vincular o agente antes da publicação.')
        if row['owner_review_status'] != 'approved':
            if one(conn, "select 1 from console_game_assignments where console_id=%s and status='pending_review' and ends_at>%s",
                   (console_id, timeutil.now())):
                raise conflict('assignment_pending_review', 'A equipe precisa aprovar o período do jogo antes da publicação.')
            raise conflict('not_approved', 'Aguarde a aprovação das alterações antes de publicar o console.')
        require_connection_tested(conn, console_id)
        net = one(conn, 'select network_download_mbps, network_upload_mbps, network_tested_at from consoles where id=%s', (console_id,))
        require_network_test(net)
        return admin._publish_console(console_id, conn=conn, owner_view=True, stripe_token=stripe_token)


# Internet mínima do local do console. O vídeo do Remote Play sai do console (upload); o download pedido pela operação
# garante folga para a casa usar a rede ao mesmo tempo.
NETWORK_MIN_DOWNLOAD_MBPS = 50
NETWORK_MIN_UPLOAD_MBPS = 15
# AUD-016: o teste vale por este prazo para publicar e republicar. Vencido não derruba console já publicado.
OWNER_NETWORK_TEST_MAX_AGE_DAYS = 30


class NetworkTestIn(BaseModel):
    download_mbps: float = Field(ge=0, le=100_000)
    upload_mbps: float = Field(ge=0, le=100_000)
    latency_ms: int = Field(ge=0, le=60_000)


def network_test_expired(row) -> bool:
    tested = row.get('network_tested_at') if row else None
    return bool(tested) and timeutil.now() - tested > timedelta(days=OWNER_NETWORK_TEST_MAX_AGE_DAYS)


def network_ok(row) -> bool:
    return bool(row and row.get('network_tested_at') and not network_test_expired(row) and float(row['network_download_mbps'] or 0) >= NETWORK_MIN_DOWNLOAD_MBPS
                and float(row['network_upload_mbps'] or 0) >= NETWORK_MIN_UPLOAD_MBPS)


def require_network_test(row) -> None:
    if network_test_expired(row):
        raise conflict('network_test_expired', f'Teste de internet vencido: ele vale por {OWNER_NETWORK_TEST_MAX_AGE_DAYS} dias. '
                       'Faça um novo teste na aba Teste de internet e publique de novo.')
    if not network_ok(row):
        raise conflict('network_too_slow', f'Faça o teste de internet na aba Teste de internet: mínimo de {NETWORK_MIN_DOWNLOAD_MBPS} Mbps de download '
                       f'e {NETWORK_MIN_UPLOAD_MBPS} Mbps de upload.')


@router.post('/consoles/{console_id}/network-test')
def save_network_test(console_id: UUID, body: NetworkTestIn, p: Principal = Depends(enrolled_owner)):
    """Resultado do teste de velocidade feito no navegador do proprietário, na mesma internet do console."""
    with tx(p.user_id) as conn:
        owned_console(conn, console_id, p.user_id, allow_published=True)
        conn.execute('''update consoles set network_download_mbps=%s, network_upload_mbps=%s, network_latency_ms=%s, network_tested_at=%s
                        where id=%s''', (round(body.download_mbps, 1), round(body.upload_mbps, 1), body.latency_ms, timeutil.now(), console_id))
        audit_event(conn, 'owner.network_tested', 'consoles', console_id,
                    details={'download_mbps': round(body.download_mbps, 1), 'upload_mbps': round(body.upload_mbps, 1), 'latency_ms': body.latency_ms})
    passed = body.download_mbps >= NETWORK_MIN_DOWNLOAD_MBPS and body.upload_mbps >= NETWORK_MIN_UPLOAD_MBPS
    return {'ok': passed, 'min_download_mbps': NETWORK_MIN_DOWNLOAD_MBPS, 'min_upload_mbps': NETWORK_MIN_UPLOAD_MBPS}


# Janela de "começa em breve": o teto do preparo configurável (prep_lead_minutes vai de 1 a 60).
IN_USE_LEAD = timedelta(minutes=60)
IN_USE_MESSAGE = 'Há sessão ou reserva ativa neste console. Espere terminar para tirar do ar.'


def _console_in_use(conn, console_id) -> bool:
    """Card 518: sessão aberta, preparo em aberto ou reserva paga não encerrada que já começou ou começa em breve.
    Vale para o aparelho físico (cadastros do mesmo console)."""
    now = timeutil.now()
    return bool(one(conn, '''select 1 where exists(select 1 from game_sessions
            where console_id in (select public.physical_console_ids(%s)) and status in ('ready','active'))
        or exists(select 1 from reservations r
            where r.console_id in (select public.physical_console_ids(%s)) and r.status in ('confirmed','active')
              and r.ends_at>%s and (r.starts_at<=%s or exists(select 1 from console_preparations p
                  where p.reservation_id=r.id and p.status in ('pending','ready'))))''',
        (console_id, console_id, now, now + IN_USE_LEAD)))


@router.post('/consoles/{console_id}/unpublish')
def owner_unpublish(console_id: UUID, p: Principal = Depends(enrolled_owner)):
    with tx(p.user_id) as conn:
        owned_console(conn, console_id, p.user_id, allow_published=True)
        # A escrita vem antes da checagem: trava a linha do console; a recusa desfaz a transação.
        conn.execute('update consoles set is_published=false, agent_capacity_released=true where id=%s', (console_id,))
        if _console_in_use(conn, console_id):
            raise conflict('console_in_use', IN_USE_MESSAGE)
        catalog_service.invalidate_after_commit(conn)
        audit_event(conn, 'owner.console_unpublished', 'consoles', console_id)
    return {'ok': True, 'message': 'Console fora do ar para novas reservas. As já pagas continuam valendo.'}


@router.get('/consoles/{console_id}/history')
def console_history(console_id: UUID, limit: int = 100, p: Principal = Depends(enrolled_owner)):
    """Filas e sessões que o console teve (jogador identificado só pelas iniciais)."""
    with tx() as conn:
        owned_console(conn, console_id, p.user_id)
        rows = all_(conn, '''
            select r.code, r.status, r.mode, r.minutes, r.starts_at, r.ends_at, r.total_cents, g.title game,
                   upper(left(u.username, 2)) || '***' player, s.seconds_used, s.end_reason, s.first_connected_at
            from reservations r join games g on g.id=r.game_id join users u on u.id=r.user_id
            left join game_sessions s on s.reservation_id=r.id
            where r.console_id=%s and r.status not in ('pending_payment','expired')
            order by r.starts_at desc limit %s
        ''', (console_id, max(1, min(limit, 500))))
    return jsonable(rows)


# ------------------------------------------------------------------ cadastro do console (portal reorganizado)
CODE_RE = re.compile(r'^[A-Z0-9-]{3,30}$')


@router.get('/agents')
def owner_agents(p: Principal = Depends(enrolled_owner)):
    """Agentes da plataforma liberados pela equipe para os proprietários escolherem."""
    with tx() as conn:
        return jsonable(all_(conn, '''select id, name, location, status from console_agents
                                      where available_to_owners and not is_simulated order by name'''))


@router.get('/consoles/code-check')
def code_check(code: str = '', p: Principal = Depends(enrolled_owner)):
    """Validação do código enquanto o proprietário digita."""
    c = code.strip().upper()
    if not CODE_RE.fullmatch(c):
        return {'valid': False, 'available': False, 'message': 'Use de 3 a 30 letras maiúsculas, números ou hífen (ex.: PS5-JOAO-01).'}
    with tx() as conn:
        taken = one(conn, 'select 1 from consoles where code=%s and deleted_at is null', (c,))
    return {'valid': True, 'available': not taken, 'message': 'Código já usado por outro console.' if taken else 'Código disponível.'}


def _owner_agent(conn, agent_id) -> None:
    a = one(conn, 'select available_to_owners, is_simulated from console_agents where id=%s', (agent_id,))
    if not a or not a['available_to_owners'] or a['is_simulated']:
        raise unprocessable('invalid_agent', 'Escolha um dos agentes disponíveis para proprietários.')


def _released_agents(conn) -> list:
    return all_(conn, '''select id from console_agents where available_to_owners and not is_simulated order by name''')


def agent_state(conn, agent_id, *, locked: bool = False) -> dict:
    """Estado do agente para a tela (somente leitura): assigned | auto_available | choice_required | pending_team.

    `locked` = console aprovado/em análise: a associação automática não acontece, só a equipe atribui."""
    if agent_id:
        return {'agent_state': 'assigned', 'available_agents': None}
    n = len(_released_agents(conn))
    if locked:
        return {'agent_state': 'pending_team', 'available_agents': n}
    return {'agent_state': 'pending_team' if n == 0 else 'auto_available' if n == 1 else 'choice_required',
            'available_agents': n}


def _agent_locked(approved_at, review_status) -> bool:
    return approved_at is not None or review_status == 'submitted'


def _alert_no_agent(console_id, name: str) -> None:
    """Avisa a equipe (transação própria: precisa sobreviver ao 409 devolvido ao proprietário)."""
    from ..services.preparation import notify_staff
    with tx() as conn:
        notify_staff(conn, 'staff_incident', {'incidente': 'Proprietário aguardando liberação de agente',
                                              'detalhe': f'Console {name}: libere um agente em Agentes (disponível para proprietários) ou atribua em Aprovações'},
                     dedupe=f'owner_no_agent:{console_id}:{timeutil.now().date().isoformat()}', link='/admin/aprovacoes')


def _owner_psn_agent_ready(conn, agent_id) -> bool:
    # Mesmo critério do transporte PSN; bloqueia remoção/alteração enquanto herda.
    agent = one(conn, '''select endpoint_url, outbound_token_enc, is_simulated from console_agents
                         where id=%s for share''', (agent_id,))
    return bool(agent and not agent['is_simulated'] and agent['endpoint_url'] and agent['outbound_token_enc'])


def prepare_owner_agent(console_id, owner_id, *, account_id=None, required: bool = True):
    """Rascunho nunca fica preso por falta de agente.

    Console do proprietário, ainda não aprovado, sem agente: com exatamente 1 agente liberado ele é associado
    automaticamente; a conta PSN do proprietário (sem agente) herda o agente do console. Com 0 ou 2+ liberados
    nada é decidido aqui: `required` devolve 409 (pendente da equipe / escolha explícita) e a equipe é alertada.
    Console aprovado e agente já definido nunca são alterados.
    """
    name = state = None
    agent = None
    with tx(owner_id) as conn:
        if console_id is None and account_id is not None:
            own = one(conn, 'select agent_id from psn_accounts where id=%s and owner_user_id=%s', (account_id, owner_id))
            if not own:
                raise not_found()
            if own['agent_id']:
                return own['agent_id']
            link = one(conn, '''select c.id from consoles c join psn_accounts a on a.id=%s and a.owner_user_id=c.owner_user_id
                                left join console_connection_configs cfg on cfg.console_id=c.id
                                where c.owner_user_id=%s and c.deleted_at is null
                                  and (c.owner_requested_psn_account_id=a.id or cfg.psn_account_id=a.id)
                                order by c.created_at limit 1''', (account_id, owner_id))
            console_id = link['id'] if link else None
            if console_id is None:
                # Só é seguro inferir o console quando há um único candidato aprovado,
                # sem outra conta PSN associada. Nunca escolha entre dois consoles.
                candidates = all_(conn, '''select c.id from consoles c
                    left join console_connection_configs cfg on cfg.console_id=c.id
                    where c.owner_user_id=%s and c.deleted_at is null and c.status<>'disabled' and c.owner_approved_at is not null
                      and coalesce(c.owner_onboarding_agent_id, cfg.agent_id, c.agent_id) is not null
                      and (c.owner_requested_psn_account_id is null or c.owner_requested_psn_account_id=%s)
                      and (cfg.psn_account_id is null or cfg.psn_account_id=%s)
                    order by c.created_at, c.id limit 2''', (owner_id, account_id, account_id))
                if len(candidates) == 1:
                    console_id = candidates[0]['id']
        if console_id is None:
            if account_id is not None and required:
                raise conflict('owner_agent_required', 'No Portal do proprietário, em Cadastro, associe esta conta PSN ao seu console e peça à equipe para autorizar o agente em Administração > Aprovação de consoles.')
            return None
        row = one(conn, '''select c.id, c.name, c.status, c.owner_approved_at, c.owner_review_status, coalesce(c.owner_onboarding_agent_id, cfg.agent_id, c.agent_id) agent_id
                           from consoles c left join console_connection_configs cfg on cfg.console_id=c.id
                           where c.id=%s and c.owner_user_id=%s and c.deleted_at is null for update of c''', (console_id, owner_id))
        if not row:
            raise not_found()
        agent, name = row['agent_id'], row['name']
        if account_id is not None and row['status'] == 'disabled':
            if required:
                raise conflict('owner_agent_required', 'No Portal do proprietário, em Cadastro, associe esta conta PSN a um console habilitado e peça à equipe para autorizar o agente em Administração > Aprovação de consoles.')
            return None
        account_agent = None
        if account_id is not None:
            own = one(conn, 'select agent_id from psn_accounts where id=%s and owner_user_id=%s', (account_id, owner_id))
            account_agent = own['agent_id'] if own else None
        # Conta que já tem agente (ex.: atribuído pela equipe) nunca é contrariada: o console não recebe outro agente.
        if not agent and not account_agent and row['owner_approved_at'] is None and row['owner_review_status'] != 'submitted':
            released = _released_agents(conn)
            if len(released) == 1:
                agent = released[0]['id']
                if account_id is not None and not _owner_psn_agent_ready(conn, agent):
                    if required:
                        raise conflict('owner_agent_required', 'Peça à equipe para autorizar e configurar o agente em Administração > Aprovação de consoles.')
                    return None
                conn.execute('update consoles set owner_onboarding_agent_id=%s where id=%s', (agent, console_id))
                audit_event(conn, 'owner.agent_auto_assigned', 'consoles', console_id, details={'agent_id': str(agent)})
            else:
                state = 'agent_pending_team' if not released else 'agent_choice_required'
        if not agent and not account_agent and not state and account_id is not None:
            state = 'owner_agent_required'
        if agent and account_id is not None and not account_agent:
            if not _owner_psn_agent_ready(conn, agent):
                if required:
                    raise conflict('owner_agent_required', 'Peça à equipe para autorizar e configurar o agente em Administração > Aprovação de consoles.')
                return None
            try:
                with conn.transaction():
                    changed = conn.execute('''update psn_accounts set agent_id=%s where id=%s and owner_user_id=%s
                                              and agent_id is null returning id''', (agent, account_id, owner_id)).fetchone()
                if changed:
                    audit_event(conn, 'psn.owner_agent_inherited', 'psn_accounts', account_id, details={'agent_id': str(agent)})
            except psycopg.errors.UniqueViolation:
                raise conflict('label_taken', 'Já existe uma conta PSN com esse rótulo neste agente.') from None
    if state == 'agent_pending_team':
        _alert_no_agent(console_id, name)
    if state and required:
        messages = {
            'agent_pending_team': 'A equipe precisa liberar o agente. O cadastro continua salvo e retoma quando ele estiver disponível.',
            'agent_choice_required': 'Escolha o agente deste console.',
            'owner_agent_required': 'No Portal do proprietário, em Cadastro, associe esta conta PSN ao seu console e peça à equipe para autorizar o agente em Administração > Aprovação de consoles.',
        }
        raise conflict(state, messages[state])
    return agent


class ConsoleEditIn(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=60)
    platform_code: Literal['PS4', 'PS5'] | None = None
    model: str | None = Field(default=None, max_length=120)
    serial_number: str | None = Field(default=None, max_length=120)
    location: str | None = Field(default=None, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    agent_id: UUID | None = None


@router.patch('/consoles/{console_id}')
def edit_console(console_id: UUID, body: ConsoleEditIn, p: Principal = Depends(enrolled_owner)):
    previous = None
    with tx(p.user_id) as conn:
        row = owned_console(conn, console_id, p.user_id, edit=True)
        fields = {k: v for k, v in body.model_dump(exclude={'agent_id', 'platform_code'}).items() if k in body.model_fields_set}
        if body.platform_code and body.platform_code != row['platform_code']:
            if body.platform_code != 'PS5':
                raise unprocessable('platform_not_accepted', 'No momento aceitamos apenas PS5.')
            if row['is_published'] or admin._future_paid(conn, console_id=console_id) or one(conn, '''
                select 1 from game_sessions where console_id=%s and status in ('ready','active')
            ''', (console_id,)):
                raise conflict('platform_in_use', 'Tire o console do ar e aguarde as reservas e sessões terminarem para trocar a plataforma.')
            if one(conn, """select 1 from console_diagnostic_runs where console_id=%s and status in ('queued','running','cancelling')""", (console_id,)):
                raise conflict('diagnostic_in_progress', 'Aguarde ou cancele o diagnóstico antes de trocar a plataforma.')
            platform = one(conn, 'select id from platforms where code=%s', (body.platform_code,))
            if not platform:
                raise unprocessable('invalid_platform', 'Plataforma indisponível.')
            if one(conn, '''
                select 1 from console_game_assignments a where a.console_id=%s
                  and a.status in ('active','pending_review') and a.ends_at>%s
                  and not exists (select 1 from game_platforms gp where gp.game_id=a.game_id and gp.platform_id=%s)
            ''', (console_id, timeutil.now(), platform['id'])):
                raise conflict('incompatible_games', 'Remova os períodos dos jogos incompatíveis em Jogos e preços antes de trocar a plataforma.')
            previous = console_ref(conn, console_id)
            accounts = psapp_cleanup.linked_accounts(conn, console_id)
            fields.update(platform_id=platform['id'], status='unconfigured')
            conn.execute("update consoles set owner_pending=owner_pending - 'connection' where id=%s", (console_id,))
            conn.execute('''update console_connection_configs
                            set method='unconfigured', network_route='lan', connection_status='unconfigured',
                                psn_account_id=null, psn_device_uid=null, console_identifier=null,
                                video_validated_at=null, audio_validated_at=null, control_validated_at=null,
                                heartbeat_validated_at=null, validated_at=null, validated_by=null, version=version+1
                            where console_id=%s''', (console_id,))
            psapp_cleanup.release_unused(conn, accounts)
            conn.execute("""update remote_play_pairings set status='revoked', revoked_at=%s
                            where console_id=%s and status in ('pending','paired')""", (timeutil.now(), console_id))
        if fields.get('name') is not None:
            fields['name'] = fields['name'].strip()
        if 'agent_id' in body.model_fields_set and body.agent_id:
            if row['owner_approved_at'] is not None and str(body.agent_id) != str(row['agent_id']):
                raise conflict('approved_console', 'Console aprovado: fale com a equipe para trocar o agente.')
            _owner_agent(conn, body.agent_id)
            conn.execute('update consoles set owner_onboarding_agent_id=%s where id=%s', (body.agent_id, console_id))
        if fields:
            sets = ', '.join(f'{k}=%s' for k in fields)
            conn.execute(f'update consoles set {sets}, updated_by=%s where id=%s', (*fields.values(), p.user_id, console_id))
        _changed(conn, row)
        audit_event(conn, 'owner.console_edited', 'consoles', console_id, details={'fields': sorted(fields)})
    admin._release_agent_connection(previous)
    return {'ok': True}


@router.delete('/consoles/{console_id}')
def delete_console(console_id: UUID, body: DeleteIn, p: Principal = Depends(enrolled_owner)):
    with tx(p.user_id) as conn:
        owned_console(conn, console_id, p.user_id, allow_published=True)
        if one(conn, """select 1 from reservations where console_id=%s and status in ('pending_payment','confirmed','active')
                        and ends_at > %s""", (console_id, timeutil.now())):
            raise conflict('has_reservations', 'Há reservas futuras neste console. Tire-o do ar e aguarde elas terminarem para excluir.')
        previous = console_ref(conn, console_id)
        retire_console(conn, console_id)
        audit_event(conn, 'owner.console_deleted', 'consoles', console_id, reason=body.reason)
    admin._release_agent_connection(previous)
    return {'ok': True}


class HourIn(BaseModel):
    weekday: int = Field(ge=0, le=6)        # 0 = domingo
    opens_at: str
    closes_at: str


class HoursIn(BaseModel):
    hours: list[HourIn] = Field(max_length=50)


@router.get('/consoles/{console_id}/hours')
def get_hours(console_id: UUID, p: Principal = Depends(enrolled_owner)):
    with tx() as conn:
        row = owned_console(conn, console_id, p.user_id)
        hours = all_(conn, '''select weekday, to_char(opens_at,'HH24:MI') opens_at, to_char(closes_at,'HH24:MI') closes_at
                              from console_operating_hours where console_id=%s order by weekday, opens_at''', (console_id,))
        return {'hours': hours, 'pending': (row['owner_pending'] or {}).get('hours')}


HOUR_RE = re.compile(r'^([01]\d|2[0-3]):[0-5]\d$')


def _valid_hours(hours: list[HourIn]) -> list[dict]:
    from datetime import time as dtime
    out = []
    for h in hours:
        if not HOUR_RE.fullmatch(h.opens_at) or not HOUR_RE.fullmatch(h.closes_at):
            raise unprocessable('validation_error', 'Horário inválido (use HH:MM).')
        o, c = dtime.fromisoformat(h.opens_at), dtime.fromisoformat(h.closes_at)
        if o >= c:
            raise unprocessable('validation_error', 'O horário de abertura precisa ser antes do fechamento.')
        out.append({'weekday': h.weekday, 'opens_at': o.strftime('%H:%M'), 'closes_at': c.strftime('%H:%M')})
    return out


def apply_hours(conn, console_id, hours: list[dict]) -> None:
    conn.execute('delete from console_operating_hours where console_id=%s', (console_id,))
    for h in hours:
        insert(conn, 'console_operating_hours', {'console_id': console_id, 'weekday': h['weekday'],
                                                 'opens_at': h['opens_at'], 'closes_at': h['closes_at']})


@router.post('/consoles/{console_id}/hours/capacity-preview')
def preview_hours(console_id: UUID, body: HoursIn, p: Principal = Depends(enrolled_owner)):
    hours = _valid_hours(body.hours)
    with tx() as conn:
        row = owned_console(conn, console_id, p.user_id)
        if row['owner_approved_at'] is not None:
            agent = agent_capacity.for_console(conn, console_id)
            previous = agent_capacity.snapshot(conn, agent)
            agent_capacity.validate(conn, agent, candidate=console_id, candidate_hours=hours, previous=previous)
    return {'ok': True}


@router.put('/consoles/{console_id}/hours')
def put_hours(console_id: UUID, body: HoursIn, p: Principal = Depends(enrolled_owner)):
    hours = _valid_hours(body.hours)
    with tx(p.user_id) as conn:
        row = owned_console(conn, console_id, p.user_id, edit=True)
        if row['owner_approved_at'] is not None:     # aprovado: vale depois da validação da equipe
            conn.execute('''update consoles set owner_review_status='changes_pending',
                            owner_pending = owner_pending || jsonb_build_object('hours', %s::jsonb, 'availability_saved', true) where id=%s''',
                         (json.dumps(hours), console_id))
            agent = agent_capacity.for_console(conn, console_id)
            previous = agent_capacity.snapshot(conn, agent)
            agent_capacity.validate(conn, agent, candidate=console_id, previous=previous)
            return {'hours': hours, 'pending': True}
        apply_hours(conn, console_id, hours)
        conn.execute("update consoles set owner_pending=owner_pending || '{\"availability_saved\":true}'::jsonb where id=%s", (console_id,))
        audit_event(conn, 'owner.console_hours_changed', 'consoles', console_id)
    return {'hours': hours, 'pending': False}


@router.get('/report')
def owner_report(date_from: str | None = None, date_to: str | None = None, console_id: UUID | None = None,
                 p: Principal = Depends(enrolled_owner)):
    """Dados do dashboard do proprietário (filtráveis por período e console)."""
    from datetime import date as ddate, timedelta
    try:
        d1 = ddate.fromisoformat(date_from) if date_from else timeutil.local(timeutil.now()).date() - timedelta(days=29)
        d2 = ddate.fromisoformat(date_to) if date_to else timeutil.local(timeutil.now()).date()
    except ValueError:
        raise unprocessable('validation_error', 'Datas inválidas.')
    if d2 < d1 or (d2 - d1).days > 366:
        raise unprocessable('validation_error', 'Escolha um período de até 1 ano.')
    tz = 'America/Fortaleza'
    args: list = [p.user_id, d1, d2]
    extra = ''
    if console_id:
        extra = ' and r.console_id=%s'
        args.append(console_id)
    # Card 503 (O1): reserva paga só com teste/simulação não gera ganho e também não entra no faturamento.
    test_only = TEST_ONLY_SETTLEMENT.replace('st.reservation_id', 'r.id')
    with tx() as conn:
        rows = all_(conn, f'''
            select r.code, {test_only} test_only, r.status, r.minutes, r.total_cents, r.starts_at, g.title game, c.name console,
                   (r.starts_at at time zone '{tz}')::date as day, s.seconds_used, s.end_reason,
                   case when not {TEST_ONLY_SETTLEMENT} and st.status<>'rejected' then st.owner_cents end owner_cents,
                   case when not {TEST_ONLY_SETTLEMENT} then st.status end settlement_status,
                   case when not {TEST_ONLY_SETTLEMENT} and st.status<>'rejected' then po.status end payout_status
            from reservations r join games g on g.id=r.game_id join consoles c on c.id=r.console_id
            left join game_sessions s on s.reservation_id=r.id
            left join owner_settlements st on st.reservation_id=r.id
            left join owner_payouts po on po.settlement_id=st.id
            where r.owner_user_id=%s and (r.starts_at at time zone '{tz}')::date between %s and %s
              and r.status not in ('pending_payment','expired'){extra}
            order by r.starts_at desc''', tuple(args))
        for row in rows:
            row['settlement_notice'] = owner_status_message(row['settlement_status']) if row['settlement_status'] in ('held', 'rejected') else None
        consoles = all_(conn, 'select id, name from consoles where owner_user_id=%s and deleted_at is null order by name', (p.user_id,))
    return jsonable({'date_from': d1.isoformat(), 'date_to': d2.isoformat(), 'consoles': consoles, 'rows': rows})


# ------------------------------------------------------------------ conexão/transmissão proposta + testes após aprovação
class ConnectionSettingsIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    ps5_option_id: str | None = Field(default=None, max_length=8192)
    ps5_selection_id: UUID | None = None
    ps5_cloud_option_id: str | None = Field(default=None, max_length=8192)
    ps5_cloud_confirmed: bool = False
    expected_version: int | None = Field(default=None, ge=1)
    # LAN é uma proposta sob a chave da etapa 7; nunca permite escolher agente.
    method: Literal['remote_play_native'] = 'remote_play_native'
    network_route: Literal['lan', 'internet_psn'] = 'internet_psn'
    console_identifier: str | None = Field(default=None, max_length=80)
    internal_host: str | None = Field(default=None, max_length=120)
    public_host: str | None = Field(default=None, max_length=253)
    public_port: int | None = Field(default=None, ge=1, le=65535)
    resolution: Literal['720p', '1080p'] = '720p'
    fps: Literal[30, 60] = 30
    bitrate_kbps: int = Field(default=6000, ge=1500, le=15000)
    standby_after_session: bool = True
    keep_awake_minutes: int = Field(default=15, ge=0, le=240)


@router.post('/consoles/{console_id}/ps5-options')
def discover_ps5_options(console_id: UUID, body: admin.Ps5DiscoveryIn,
                         p: Principal = Depends(enrolled_owner)):
    from ..services.ps5_discovery import discover
    return discover(console_id, body.account_id, owner_user_id=p.user_id,
                    **({'agent_id': body.agent_id} if body.agent_id else {}))


@router.post('/consoles/{console_id}/ps5-cloud-options')
def discover_ps5_cloud_options(console_id: UUID, body: admin.Ps5DiscoveryIn,
                               p: Principal = Depends(enrolled_owner)):
    from ..services.ps5_cloud_discovery import discover_cloud_options
    return discover_cloud_options(console_id, body.account_id, owner_user_id=p.user_id,
                                  **({'agent_id': body.agent_id} if body.agent_id else {}))


@router.put('/consoles/{console_id}/ps5-cloud-binding')
def set_ps5_cloud_binding(console_id: UUID, body: admin.Ps5CloudBindingIn,
                          p: Principal = Depends(enrolled_owner)):
    return jsonable(ps5_cloud.save_cloud_binding(
        console_id, body.account_id, body.option_id, body.confirmed, p,
        owner_user_id=p.user_id, agent_id=body.agent_id,
    ))


class Ps5CloudSyncIn(BaseModel):
    # Confirmação do proprietário: obrigatória para gravar em console já aprovado (gera nova análise).
    confirm: bool = False


@router.post('/consoles/{console_id}/ps5-cloud-sync')
def sync_ps5_cloud_binding(console_id: UUID, body: Ps5CloudSyncIn | None = None,
                           p: Principal = Depends(enrolled_owner)):
    with tx() as conn:
        owned_console(conn, console_id, p.user_id)
    return jsonable(ps5_cloud.sync_owner_cloud_binding(console_id, p, explicit=bool(body and body.confirm)))


@router.delete('/consoles/{console_id}/ps5-cloud-binding')
def delete_ps5_cloud_binding(console_id: UUID, body: DeleteIn,
                             p: Principal = Depends(enrolled_owner)):
    return jsonable(ps5_cloud.remove_cloud_binding(console_id, body.reason, p, owner_user_id=p.user_id))


@router.get('/consoles/{console_id}/connection-settings')
def get_connection_settings(console_id: UUID, p: Principal = Depends(enrolled_owner)):
    with tx() as conn:
        row = owned_console(conn, console_id, p.user_id)
        cfg = one(conn, '''select method, network_route, console_identifier, internal_host, public_host, public_port, resolution, fps,
                           bitrate_kbps, standby_after_session, keep_awake_minutes, validated_at, video_validated_at, audio_validated_at,
                           control_validated_at, heartbeat_validated_at, connection_status, version, ps5_selection_id,
                           psn_account_id
                           from console_connection_configs where console_id=%s''', (console_id,))
        pending = (row['owner_pending'] or {}).get('connection')
        if cfg:
            account = cfg.pop('psn_account_id', None)
            ref = cfg.pop('ps5_selection_id', None)
            cfg.update(connection_config.ps5_selection.selection_summary(conn, console_id, ref, account))
        if pending:
            pending = dict(pending)
            ref = pending.pop('ps5_selection_id', None)
            pending.update(connection_config.ps5_selection.selection_summary(
                conn, console_id, ref, row.get('requested_account')))
        return jsonable({'current': cfg, 'pending': pending,
                         'cloud_binding': ps5_cloud.cloud_binding_summary(conn, console_id)})


@router.get('/consoles/{console_id}/video-quality')
def get_owner_console_video_quality(console_id: UUID, p: Principal = Depends(enrolled_owner)):
    from ..services import video_quality
    return video_quality.get_console_video_quality(str(console_id), owner_user_id=p.user_id)


@router.put('/consoles/{console_id}/connection-settings')
def put_connection_settings(console_id: UUID, body: ConnectionSettingsIn, p: Principal = Depends(enrolled_owner)):
    """Proposta do proprietário: aplicada (com o agente) depois que a equipe aprovar, no botão "Aplicar e testar"."""
    if body.network_route != 'lan':
        body.internal_host = None
    body.public_host, body.public_port = None, None
    cloud_prepared = None
    if body.ps5_cloud_option_id:
        with tx() as conn:
            preview = owned_console(conn, console_id, p.user_id, edit=True)
            account_id = preview.get('requested_account')
            if preview['platform_code'] != 'PS5' or not account_id:
                raise unprocessable('ps5_cloud_invalid', 'Vínculo Cloud só se aplica a PS5 com conta PSN vinculada.')
        cloud_prepared = ps5_cloud.prepare_cloud_binding(
            console_id, account_id, body.ps5_cloud_option_id, body.ps5_cloud_confirmed,
            owner_user_id=p.user_id,
        )
    elif body.network_route == 'lan':
        # R1: propor troca para LAN (que removeria a conta PSN / invalidaria o vínculo Cloud)
        # não pode contornar suspensão Cloud ativa. Verifica posse antes de sondar suspensão.
        has_active_cloud = False
        with tx() as conn:
            owned_console(conn, console_id, p.user_id, edit=True)
            if ps5_cloud._table_exists(conn):
                has_active_cloud = bool(one(
                    conn,
                    'select 1 from ps5_cloud_bindings where console_id=%s and invalidated_at is null limit 1',
                    (console_id,),
                ))
        if has_active_cloud:
            ps5_cloud._check_no_active_suspension(None, console_id)
    try:
        with tx(p.user_id) as conn:
            row = owned_console(conn, console_id, p.user_id, edit=True)
            data = connection_config.validate_proposal(conn, console_id, row, body,
                                                       row.get('requested_account'), p.user_id)
            cloud_summary = None
            if cloud_prepared:
                cloud_verified = ps5_cloud.verify_prepared_cloud_binding(
                    conn, console_id, row.get('requested_account'), cloud_prepared,
                    owner_user_id=p.user_id, require_saved_connection=False,
                )
                cloud_summary = ps5_cloud.persist_verified_cloud_binding(
                    conn, console_id, row.get('requested_account'), cloud_verified, p,
                    owner_user_id=p.user_id, check_idle=True, schedule_inventory_refresh=True,
                )
            current = (row['owner_pending'] or {}).get('connection') or one(conn, '''
                select method, network_route, console_identifier, internal_host, public_host, public_port,
                       resolution, fps, bitrate_kbps, standby_after_session, keep_awake_minutes
                from console_connection_configs where console_id=%s
            ''', (console_id,))
            changed = not current or any(current.get(k) != data.get(k) for k in data) or (cloud_prepared is not None)
            conn.execute('''update consoles set owner_pending = owner_pending || jsonb_build_object('connection', %s::jsonb) where id=%s''',
                         (json.dumps(data), console_id))
            if changed:
                _changed(conn, row)
                if row['owner_approved_at'] is None:
                    _invalidate_connection_tests(conn, console_id)
            audit_event(conn, 'owner.connection_proposed', 'consoles', console_id)
    except (psycopg.IntegrityError, psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure):
        if cloud_prepared is not None:
            raise conflict('ps5_cloud_binding_conflict',
                           'Este PS5 Cloud já está vinculado a outro aparelho físico ou titular. Confira o cadastro.') from None
        raise
    result = {**data, 'pending': True}
    if cloud_summary is not None:
        result['cloud_binding'] = cloud_summary
    return jsonable(result)


def _psn_for(conn, console_id, *, lock=False) -> dict | None:
    c = one(conn, '''select coalesce(c.owner_requested_psn_account_id, cfg.psn_account_id) acc from consoles c
                     left join console_connection_configs cfg on cfg.console_id=c.id where c.id=%s''', (console_id,))
    return one(conn, 'select * from psn_accounts where id=%s' + (' for share' if lock else ''),
               (c['acc'],)) if c and c['acc'] else None


@router.post('/consoles/{console_id}/diagnostics', status_code=202)
def owner_run_diagnostics(console_id: UUID, p: Principal = Depends(enrolled_owner)):
    """Depois da aprovação: aplica a conexão proposta (com o agente e a conta PSN aprovados) e roda todos os testes."""
    with tx() as conn:
        row = owned_console(conn, console_id, p.user_id, allow_published=True)
        if row['owner_approved_at'] is None or not row['agent_id']:
            raise conflict('not_approved', 'Os testes ficam liberados depois que a equipe aprovar e vincular o agente.')
        if row['owner_review_status'] != 'approved':
            raise conflict('configuration_pending_review', 'Aguarde a aprovação das alterações antes de testar o console.')
        admin.require_no_active_session(conn, console_id)
        pending = (row['owner_pending'] or {}).get('connection')
        cfg = one(conn, 'select * from console_connection_configs where console_id=%s', (console_id,))
        acc = _psn_for(conn, console_id)
        needs_psn = (pending or cfg or {}).get('network_route') == 'internet_psn'
        ps5_psn = row['platform_code'] == 'PS5' and needs_psn
        if ps5_psn:
            connection_config.require_ps5_psn(conn, connection_config.ps5_discovery._CONTRACT)
        if needs_psn and (not acc or acc['status'] != 'linked'):
            raise conflict('psn_login_required', 'Faça o login Sony da conta PSN do console (menu Contas PSN) antes de testar.')
        if not pending and (not cfg or cfg['method'] == 'unconfigured'):
            raise conflict('not_configured', 'Configure a conexão e a transmissão do console antes de testar.')
    if acc and acc['agent_id'] is None:      # conta escolhida depois da aprovação: passa a usar o agente do console
        try:
            with tx(p.user_id) as conn:
                conn.execute('update psn_accounts set agent_id=%s where id=%s and agent_id is null', (row['agent_id'], acc['id']))
        except psycopg.errors.UniqueViolation:
            raise conflict('label_taken', 'Já existe uma conta PSN com esse nome no agente. Renomeie a conta e tente de novo.')
    if acc and acc['credentials_enc']:       # login Sony feito no portal: entrega ao cofre do agente antes do teste
        psn_accounts.push_server_credentials(acc['id'])
    target_psn = acc['id'] if acc and needs_psn else None
    psn_changed = bool(cfg and needs_psn and target_psn and str(cfg['psn_account_id'] or '') != str(target_psn))
    applied = False
    if pending or psn_changed or ps5_psn:
        # A proposta só contém os campos editáveis pelo proprietário. Preserve as demais
        # opções aplicadas pela equipe, inclusive quando apenas a conta PSN mudou.
        data = {k: cfg[k] for k in connection_config.ConnectionIn.model_fields if cfg and k in cfg and k != 'reason'}
        data.update(pending or {})
        if data.get('network_route') == 'lan':
            # Uma proposta LAN não reutiliza a associação privada da rota PSN.
            data.pop('ps5_selection_id', None)
            data.pop('psn_device_uid', None)
        data.update(agent_id=row['agent_id'], psn_account_id=target_psn,
                    reason='Configuração enviada pelo proprietário e aprovada pela equipe.')
        data['expected_version'] = cfg['version']
        conn_in = connection_config.ConnectionIn(**data)
        result = connection_config.apply_connection(console_id, conn_in, p, owner_user_id=p.user_id,
                                                    approved_proposal=pending, only_if_changed=True)
        applied = result['applied']
    with tx(p.user_id) as conn:
        current = owned_console(conn, console_id, p.user_id, edit=True, allow_published=True)
        latest = one(conn, 'select version from console_connection_configs where console_id=%s', (console_id,))
        current_account = _psn_for(conn, console_id, lock=True) if needs_psn else None
        if needs_psn and (not current_account or str(current_account['id']) != str(target_psn)
                          or current_account['status'] != 'linked'
                          or str(current_account['agent_id']) != str(row['agent_id'])):
            raise conflict('psn_login_required', 'A conta PSN mudou. Valide a conta antes de testar.')
        expected = cfg['version'] + int(applied)
        if (current['owner_review_status'] != 'approved' or not current['owner_approved_at']
                or str(current['agent_id']) != str(row['agent_id']) or latest['version'] != expected
                or (current['owner_pending'] or {}).get('connection')):
            raise conflict('configuration_pending_review', 'A configuração mudou. Recarregue antes de testar.')
        admin.require_no_active_session(conn, console_id)
        active = one(conn, "select id, status from console_diagnostic_runs where console_id=%s and status in ('queued','running','cancelling')",
                     (console_id,))
        if active:
            return jsonable(active)
        run = insert(conn, 'console_diagnostic_runs', {
            'console_id': console_id, 'requested_by': p.user_id, 'created_at': timeutil.now(),
        }, returning='id, status')
        audit_event(conn, 'owner.diagnostics_queued', 'console_diagnostic_runs', run['id'])
    from ..diagnostic_worker import wake_diagnostics  # import tardio: o worker importa o admin
    wake_diagnostics()
    return jsonable(run)


@router.get('/consoles/{console_id}/diagnostics')
def owner_diagnostics(console_id: UUID, p: Principal = Depends(enrolled_owner)):
    with tx() as conn:
        owned_console(conn, console_id, p.user_id)
        run = one(conn, '''select id, status, results, error, created_at, finished_at, requested_by=%s can_cancel
                           from console_diagnostic_runs where console_id=%s order by created_at desc limit 1''',
                  (p.user_id, console_id))
        cfg = one(conn, '''select validated_at, video_validated_at, audio_validated_at, control_validated_at, heartbeat_validated_at,
                           connection_status, method, network_route from console_connection_configs where console_id=%s''', (console_id,))
    return jsonable({'run': run, 'validation': cfg})


@router.post('/consoles/{console_id}/diagnostics/{run_id}/cancel')
def owner_cancel_diagnostics(console_id: UUID, run_id: UUID, p: Principal = Depends(enrolled_owner)):
    with tx(p.user_id) as conn:
        owned_console(conn, console_id, p.user_id, allow_published=True)
        if not one(conn, 'select 1 from console_diagnostic_runs where id=%s and console_id=%s and requested_by=%s',
                   (run_id, console_id, p.user_id)):
            raise not_found()
        return admin.cancel_console_diagnostic(conn, console_id, run_id)


# ------------------------------------------------------------------ exclusões do proprietário
@router.delete('/psn-accounts/{account_id}')
def delete_psn_account(account_id: UUID, body: DeleteIn, p: Principal = Depends(enrolled_owner)):
    return psn_accounts.remove_account_record(account_id, body.reason, owner_id=p.user_id)


@router.delete('/consoles/{console_id}/games/{assignment_id}')
def delete_game_window(console_id: UUID, assignment_id: UUID, body: DeleteIn, p: Principal = Depends(enrolled_owner)):
    with tx(p.user_id) as conn:
        row = owned_console(conn, console_id, p.user_id, edit=True)
        a = one(conn, "select * from console_game_assignments where id=%s and console_id=%s and status in ('active','pending_review') for update",
                (assignment_id, console_id))
        if not a:
            raise not_found('Período não encontrado.')
        if one(conn, """select 1 from reservations where assignment_id=%s and status in ('pending_payment','confirmed','active')""", (assignment_id,)):
            raise conflict('has_reservations', 'Há reservas neste período. Aguarde elas terminarem para excluir.')
        conn.execute("update console_game_assignments set status='cancelled', updated_by=%s where id=%s", (p.user_id, assignment_id))
        catalog_service.invalidate_after_commit(conn)
        if a['status'] == 'active':
            _changed(conn, row)
        audit_event(conn, 'owner.game_window_deleted', 'console_game_assignments', assignment_id, reason=body.reason)
    return {'ok': True}


@router.delete('/consoles/{console_id}/game-drafts/{game_id}')
def delete_owner_game(console_id: UUID, game_id: UUID, body: DeleteIn, p: Principal = Depends(enrolled_owner)):
    with tx(p.user_id) as conn:
        owned_console(conn, console_id, p.user_id, edit=True)
        g = one(conn, "select id from games where id=%s and created_by=%s and deleted_at is null for update", (game_id, p.user_id))
        if not g:
            raise not_found('Só é possível excluir jogos cadastrados por você.')
        if admin._future_paid_for_game(conn, game_id):
            raise conflict('has_reservations', 'Há reservas deste jogo. Aguarde elas terminarem para excluir.')
        if one(conn, """select 1 from console_game_assignments a join consoles c on c.id=a.console_id
                        where a.game_id=%s and a.status in ('active','pending_review') and a.ends_at>%s
                          and c.deleted_at is null and c.owner_user_id is distinct from %s""", (game_id, timeutil.now(), p.user_id)):
            raise conflict('game_in_use', 'Este jogo está vinculado a outro proprietário ou à plataforma. Peça à equipe para revisar o vínculo.')
        conn.execute("""update console_game_assignments set status='cancelled' where game_id=%s and status in ('active','pending_review')""", (game_id,))
        conn.execute("update games set deleted_at=%s, status='archived' where id=%s", (timeutil.now(), game_id))
        catalog_service.invalidate_after_commit(conn)
        audit_event(conn, 'owner.game_deleted', 'games', game_id, reason=body.reason)
    return {'ok': True}


class MultiplayerConsoleIn(BaseModel):
    enabled: StrictBool
    guest_psn_account_id: UUID | None = None


@router.put('/consoles/{console_id}/multiplayer')
@multiplayer.translate_conflicts
def configure_multiplayer(console_id: UUID, body: MultiplayerConsoleIn, p: Principal = Depends(enrolled_owner)):
    with tx(p.user_id) as conn:
        if body.enabled:
            multiplayer.require_access(conn, p.user_id)
        owned_console(conn, console_id, p.user_id)
        if not body.enabled and not multiplayer.allowed(conn, p.user_id):
            existing = one(conn, 'select multiplayer_sale_enabled,guest_psn_account_id,multiplayer_primary_suspended from consoles where id=%s', (console_id,))
            if not existing['multiplayer_sale_enabled'] and not existing['guest_psn_account_id'] and not existing['multiplayer_primary_suspended']:
                raise not_found()
        guest_to_lock = body.guest_psn_account_id if body.enabled else one(conn, 'select guest_psn_account_id from consoles where id=%s', (console_id,))['guest_psn_account_id']
        if guest_to_lock:
            one(conn, 'select id from psn_accounts where id=%s for update', (guest_to_lock,))
        conn.execute("select pg_advisory_xact_lock(hashtext('mel0049-multiplayer'))")
        console = owned_console(conn, console_id, p.user_id, edit=True)
        if console['platform_code'] != 'PS5':
            raise not_found()
        if body.enabled:
            if body.guest_psn_account_id is None:
                raise unprocessable('multiplayer_guest_required', 'Selecione a conta B.')
            multiplayer.validate_guest(conn, console_id, body.guest_psn_account_id)
        elif one(conn, """select 1 from reservations where console_id=%s and player_count=2
                      and status in ('pending_payment','confirmed','active') and ends_at>now()""", (console_id,)):
            raise conflict('multiplayer_future_reservations', 'Há reservas multiplayer futuras ou em andamento.')
        conn.execute('update consoles set multiplayer_sale_enabled=%s, guest_psn_account_id=%s, multiplayer_primary_suspended=false, multiplayer_primary_needs_review=false where id=%s',
                     (body.enabled, body.guest_psn_account_id if body.enabled else None, console_id))
        _changed(conn, console)
        audit_event(conn, 'owner.multiplayer_changed', 'consoles', console_id)
    return {'ok': True}


@router.put('/consoles/{console_id}/games/{game_id}/multiplayer')
@multiplayer.translate_conflicts
def request_game_multiplayer(console_id: UUID, game_id: UUID, p: Principal = Depends(enrolled_owner)):
    with tx(p.user_id) as conn:
        multiplayer.require_access(conn, p.user_id)
        console = owned_console(conn, console_id, p.user_id, edit=True)
        state = one(conn, 'select multiplayer_sale_enabled from consoles where id=%s', (console_id,))
        if not state['multiplayer_sale_enabled'] or not one(conn, "select 1 from console_game_assignments where console_id=%s and game_id=%s and status in ('active','pending_review')", (console_id, game_id)):
            raise conflict('multiplayer_assignment_required', 'Habilite a venda e vincule o jogo primeiro.')
        conn.execute("""insert into console_game_multiplayer(console_id,game_id,requested_by)
          values (%s,%s,%s) on conflict(console_id,game_id) do update set requested_by=excluded.requested_by,
          requested_at=now(), decision=null, decided_by=null, decided_at=null, notes=''""", (console_id,game_id,p.user_id))
        _changed(conn, console)
        audit_event(conn, 'owner.multiplayer_game_requested', 'consoles', console_id)
    return {'ok': True}


@router.get('/consoles/{console_id}/multiplayer')
def get_multiplayer(console_id: UUID, p: Principal = Depends(enrolled_owner)):
    with tx() as conn:
        multiplayer.require_access(conn, p.user_id)
        owned_console(conn, console_id, p.user_id)
        console = one(conn, 'select multiplayer_sale_enabled, guest_psn_account_id from consoles where id=%s', (console_id,))
        games = all_(conn, 'select game_id, decision, notes from console_game_multiplayer where console_id=%s', (console_id,))
    return jsonable({'enabled': console['multiplayer_sale_enabled'], 'guest_psn_account_id': console['guest_psn_account_id'], 'games': games})
