"""Política de acesso e validações do cadastro multiplayer."""
from functools import wraps

import psycopg

from ..core.db import one, all_
from ..core.errors import conflict, not_found
from . import profile_policy
from .settings_store import get_settings, without_settings_snapshot


def allowed(conn, user_id):
    conn.execute("select pg_advisory_xact_lock_shared(hashtext('mel0049-access'))")
    with without_settings_snapshot():
        settings = get_settings(conn)
    users = settings.get('multiplayer_test_users')
    if not isinstance(users, list) or len(users) > 2 or any(not isinstance(v, str) for v in users) or len(set(users)) != len(users):
        return False
    return settings.get('multiplayer_enabled') is True or str(user_id) in users


def require_access(conn, user_id):
    if not allowed(conn, user_id):
        raise not_found()


def validate_guest(conn, console_id, guest_id, *, agent_id=None, primary_id=None):
    console = one(conn, """select c.*, p.code platform_code, cfg.psn_account_id,
        coalesce(c.owner_onboarding_agent_id,cfg.agent_id) agent_id
        from consoles c join platforms p on p.id=c.platform_id
        left join console_connection_configs cfg on cfg.console_id=c.id
        where c.id=%s for update of c""", (console_id,))
    guest = one(conn, 'select * from psn_accounts where id=%s for update', (guest_id,))
    if not console or console['platform_code'] != 'PS5' or not guest or not guest['multiplayer_guest']:
        raise conflict('multiplayer_invalid_guest', 'Conta B inválida para este PS5.')
    if guest['status'] != 'linked' or not guest['account_id'] or guest['credentials_enc'] is not None:
        raise conflict('multiplayer_guest_login', 'Conclua o login da conta B.')
    if guest['owner_user_id'] != console['owner_user_id'] or not (agent_id or console['agent_id']) or guest['agent_id'] != (agent_id or console['agent_id']):
        raise conflict('multiplayer_guest_owner', 'Conta B deve pertencer ao proprietário e ao agente do console.')
    identity = profile_policy.normalize_account(guest['account_id'])
    principals = all_(conn, 'select account_id from psn_accounts where id=any(%s::uuid[])', ([x for x in (console['owner_requested_psn_account_id'],console['psn_account_id'],primary_id) if x],))
    if not principals or any(not row['account_id'] for row in principals):
        raise conflict('multiplayer_primary_required', 'Conclua o login da conta A antes de configurar a conta B.')
    if any(row['account_id'] and profile_policy.normalize_account(row['account_id']) == identity for row in principals):
        raise conflict('multiplayer_same_account', 'As contas A e B devem ser diferentes.')
    if one(conn, "select 1 from psapp_links l join psn_accounts a on a.id=l.psn_account_id where public.profile_sony_account(a.account_id)=%s and (l.state='active' or l.cleanup_pending)", (identity,)):
        raise conflict('multiplayer_guest_app', 'A conta B não pode usar PlayStation App.')
    primary_accounts = all_(conn, """select a.account_id from consoles c left join console_connection_configs cfg on cfg.console_id=c.id
        join psn_accounts a on a.id in (c.owner_requested_psn_account_id, cfg.psn_account_id) where a.account_id is not null""")
    if any(profile_policy.normalize_account(row['account_id']) == identity for row in primary_accounts):
        raise conflict('multiplayer_guest_primary', 'A conta B não pode ser titular de outro console.')
    others = all_(conn, """select a.account_id from consoles c join psn_accounts a on a.id=c.guest_psn_account_id
        where c.id<>%s and a.account_id is not null""", (console_id,))
    if any(profile_policy.normalize_account(row['account_id']) == identity for row in others):
        raise conflict('multiplayer_guest_in_use', 'Conta B já está associada a outro console.')
    return console


def translate_conflicts(fn):
    """Conflitos concorrentes não devem expor SQL nem se apresentar como erro interno."""
    @wraps(fn)
    def guarded(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure):
            raise conflict('multiplayer_conflict', 'Os dados multiplayer mudaram. Atualize e tente novamente.') from None
        except (psycopg.errors.UniqueViolation, psycopg.errors.CheckViolation) as error:
            message = error.diag.message_primary or ''
            constraint = error.diag.constraint_name or ''
            if not (message.startswith(('Conta B ', 'Contas A e B ', 'Agente da conta B ', 'Finalidade da conta '))
                    or constraint in ('consoles_multiplayer_guest_required', 'consoles_multiplayer_guest_uk')):
                raise
            raise conflict('multiplayer_conflict', 'Os dados multiplayer mudaram. Atualize e tente novamente.') from None
    return guarded
