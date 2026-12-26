"""Persistência, despacho ps5_cloud_v1, publicação e higiene de órfãos Cloud PS5 (Card #337)."""
from __future__ import annotations

import logging
import re
import uuid

from psycopg import IntegrityError
from psycopg.errors import DeadlockDetected, SerializationFailure

from ..core import security
from ..core.db import all_, audit_event, one, table_exists, tx
from ..core.errors import AppError, conflict, not_found, unprocessable
from . import ps5_cloud_discovery as discovery
from .profile_policy import normalize_account
from .settings_store import get_settings

PS5_CLOUD_CAPABILITY = discovery.PS5_CLOUD_CAPABILITY
CLOUD_HMAC_NS = 'ps5-cloud-device-v1'
CLOUD_DUID_RE = re.compile(r'^[A-Za-z0-9_-]{1,256}$')
log = logging.getLogger(__name__)


def _table_exists(conn) -> bool:
    """Compatível com PostgreSQL (produção/CI) e esquemas mínimos de testes unitários."""
    return table_exists(conn, 'ps5_cloud_bindings', lambda: _probe_table(conn))


def _probe_table(conn) -> bool:
    try:
        row = conn.execute("select to_regclass('public.ps5_cloud_bindings') tbl").fetchone()
        return bool(row and row.get('tbl'))
    except Exception:
        try:
            row = conn.execute(
                "select name from sqlite_master where type='table' and name='ps5_cloud_bindings'"
            ).fetchone()
            return bool(row)
        except Exception:
            return False


def _cloud_hmac(duid: str) -> str:
    return security.hmac_hex(CLOUD_HMAC_NS, duid)


def cloud_binding_summary(conn, console_id) -> dict:
    """Projeção segura para o painel admin e portal do proprietário (nunca expõe DUID)."""
    row = one(conn, '''select p.code platform_code, c.owner_user_id, c.owner_ps5_cloud_binding_id,
                       c.owner_requested_psn_account_id, coalesce(c.owner_onboarding_agent_id, cfg.agent_id) agent_id,
                       cfg.method, cfg.psn_account_id, cfg.ps5_cloud_binding_id
                       from consoles c join platforms p on p.id=c.platform_id
                       left join console_connection_configs cfg on cfg.console_id=c.id
                       where c.id=%s''', (console_id,))
    if not row or row['platform_code'] != 'PS5':
        return {'status': 'unsupported', 'display_name': None, 'confirmed_at': None,
                'approved_at': None, 'revision': None, 'psapp_ready': False}
    account_id = row['psn_account_id'] or row['owner_requested_psn_account_id']
    psapp_ready = False
    if account_id:
        link = one(conn, '''select a.account_id, l.state, l.cleanup_pending, l.confirmed_account_id
                            from psn_accounts a left join psapp_links l on l.psn_account_id=a.id
                            where a.id=%s and a.status='linked' and a.agent_action is null''', (account_id,))
        if link and link['state'] == 'active' and not link['cleanup_pending']:
            try:
                psapp_ready = normalize_account(link['account_id']) == normalize_account(link['confirmed_account_id'])
            except Exception:
                psapp_ready = False
    if not _table_exists(conn):
        return {'status': 'missing' if psapp_ready else 'psapp_required', 'display_name': None,
                'confirmed_at': None, 'approved_at': None, 'revision': None, 'psapp_ready': psapp_ready}

    active_id = row['ps5_cloud_binding_id']
    proposed_id = row['owner_ps5_cloud_binding_id']
    binding = None
    if active_id:
        binding = one(conn, '''select id, display_name, revision, confirmed_at, approved_at, invalidated_at
                               from ps5_cloud_bindings where id=%s and console_id=%s and invalidated_at is null''',
                      (active_id, console_id))
    if binding and binding['approved_at'] is not None:
        return {
            'status': 'active',
            'display_name': binding['display_name'],
            'confirmed_at': binding['confirmed_at'],
            'approved_at': binding['approved_at'],
            'revision': binding['revision'],
            'psapp_ready': psapp_ready,
        }
    if proposed_id:
        proposal = one(conn, '''select id, display_name, revision, confirmed_at, approved_at, invalidated_at
                                from ps5_cloud_bindings where id=%s and console_id=%s and invalidated_at is null''',
                       (proposed_id, console_id))
        if proposal:
            return {
                'status': 'approved_pending_apply' if proposal['approved_at'] is not None else 'proposed',
                'display_name': proposal['display_name'],
                'confirmed_at': proposal['confirmed_at'],
                'approved_at': proposal['approved_at'],
                'revision': proposal['revision'],
                'psapp_ready': psapp_ready,
            }
    return {
        'status': 'missing' if psapp_ready else 'psapp_required',
        'display_name': None,
        'confirmed_at': None,
        'approved_at': None,
        'revision': None,
        'psapp_ready': psapp_ready,
    }


def _check_no_active_suspension(conn, console_id):
    """Impede remover/substituir vínculo Cloud para contornar quarentena ativa no agente."""
    from . import cloud_suspension
    try:
        current = cloud_suspension.status(console_id)
    except AppError:
        return
    if current.get('active'):
        raise conflict('cloud_suspension_active',
                       'Existe uma suspensão Cloud ativa neste console. Aguarde ou libere a suspensão antes de alterar o vínculo.')


def prepare_cloud_binding(console_id, account_id, option_id, confirmed, *,
                          owner_user_id=None, agent_id=None) -> dict:
    """Valida confirmação explícita, checa suspensão ativa (R1) e revalida na Sony fora de lock do banco."""
    if confirmed is not True:
        raise unprocessable('confirmation_required', 'Confirme explicitamente que este é o PS5 correto antes de salvar.')
    with tx() as conn:
        resolved = discovery.resolve_cloud_option(option_id, console_id, account_id,
                                                  owner_user_id=owner_user_id, conn=conn, agent_id=agent_id)
        has_existing = _table_exists(conn) and bool(one(
            conn,
            'select 1 from ps5_cloud_bindings where console_id=%s and invalidated_at is null',
            (console_id,),
        ))
    # R1: trocar DUID de vínculo existente não pode contornar suspensão Cloud ativa.
    if has_existing:
        _check_no_active_suspension(None, console_id)
    # Revalida na Sony via PlayStation App fora de qualquer lock do banco.
    fresh = discovery.discover_cloud_options(console_id, account_id,
                                             owner_user_id=owner_user_id, agent_id=agent_id)
    return {
        'resolved': resolved,
        'fresh': fresh,
        'option_id': option_id,
        'account_id': account_id,
        'agent_id': agent_id,
    }


def verify_prepared_cloud_binding(conn, console_id, account_id, prepared, *,
                                  owner_user_id=None, agent_id=None,
                                  require_saved_connection=False) -> dict:
    """Revalida sob lock o contexto, o token original e a consulta atual da Sony antes de persistir."""
    c, a, link = discovery._context(conn, console_id, account_id, owner_user_id, lock=True, agent_id=agent_id)
    if require_saved_connection and owner_user_id is None:
        saved_agent_id = c['saved_agent_id'] if 'saved_agent_id' in c else c['agent_id']
        if a.get('agent_id') is not None and str(a['agent_id']) != str(saved_agent_id or ''):
            raise conflict(
                'ps5_connection_save_required',
                'Salve primeiro a configuração de agente e conta PSN do console (ou confirme o vínculo Cloud junto em "Salvar configuração").',
            )
    resolved = prepared['resolved']
    fresh_match = None
    for opt in prepared['fresh']['options']:
        if opt.get('option_id'):
            candidate = discovery.resolve_cloud_option(
                opt['option_id'], console_id, account_id,
                owner_user_id=owner_user_id, conn=conn, agent_id=agent_id,
            )
            if candidate['cloud_duid'] == resolved['cloud_duid']:
                fresh_match = candidate
                break
    if not fresh_match:
        raise conflict('ps5_cloud_option_invalid',
                       'O console escolhido não foi encontrado na consulta atual do PlayStation App. Consulte novamente.')
    # Reconfirma que a opção original continua íntegra e válida sob lock.
    rechecked = discovery.resolve_cloud_option(prepared['option_id'], console_id, account_id,
                                               owner_user_id=owner_user_id, conn=conn, agent_id=agent_id)
    if rechecked['cloud_duid'] != resolved['cloud_duid']:
        raise conflict('ps5_cloud_option_invalid', discovery._INVALID)
    return {
        'console': c,
        'account': a,
        'link': link,
        'cloud_duid': resolved['cloud_duid'],
        'display_name': fresh_match['display_name'],
        'previously_linked': rechecked['previously_linked'],
    }


def _require_remote_selection(conn, console_id, account_id):
    """Cloud não substitui a identidade Remote Play exigida pelo inventário PSN."""
    context = one(conn, '''select cfg.network_route,
        c.owner_pending->'connection'->>'network_route' proposed_route,
        exists(select 1 from ps5_console_selections s
            where s.id in (cfg.ps5_selection_id,c.owner_ps5_selection_id)
              and s.console_id=c.id and s.psn_account_id=%s
              and s.invalidated_at is null
              and s.physical_device_id=c.physical_device_id
              and s.owner_user_id is not distinct from c.owner_user_id) selected
        from consoles c join console_connection_configs cfg on cfg.console_id=c.id
        where c.id=%s''', (account_id, console_id))
    if context and (context.get('network_route') == 'internet_psn'
                    or context.get('proposed_route') == 'internet_psn') and not context.get('selected'):
        raise conflict('ps5_selection_required',
                       'Em Conexão e transmissão, consulte os consoles PS5, escolha o console '
                       'e salve a configuração para gravar a seleção Remote Play e o vínculo Cloud juntos.')


def persist_verified_cloud_binding(conn, console_id, account_id, verified, principal, *,
                                   owner_user_id=None, check_idle=True,
                                   schedule_inventory_refresh=True, trigger: str | None = None) -> dict:
    """Persiste o vínculo Cloud já verificado dentro da transação atual, respeitando todas as constraints da 105."""
    if check_idle:
        from .connection_config import _ensure_idle
        _ensure_idle(conn, console_id)
    from .psapp_flow import guard_console_change
    guard_console_change(conn, console_id)
    _require_remote_selection(conn, console_id, account_id)

    c = verified['console']
    link = verified['link']
    cloud_duid = verified['cloud_duid']
    origin = 'reconfirmed_hardware_v1' if verified['previously_linked'] else 'psapp_discovery_v1'
    conn.execute('''update ps5_cloud_bindings
                    set invalidated_at=clock_timestamp(), invalidation_reason='replaced'
                    where console_id=%s and invalidated_at is null''', (console_id,))
    is_admin = owner_user_id is None
    row = one(conn, '''insert into ps5_cloud_bindings
        (console_id, psn_account_id, physical_device_id, owner_user_id,
         psapp_vault_ref, psapp_link_revision, cloud_duid_enc, cloud_duid_hmac,
         display_name, origin, revision, confirmed_by, approved_by, approved_at)
        values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,
                (select coalesce(max(revision),0)+1 from ps5_cloud_bindings where console_id=%s),
                %s, %s, case when %s then clock_timestamp() else null end)
        returning id, revision, display_name, confirmed_at, approved_at''',
        (console_id, account_id, c['physical_device_id'], c['owner_user_id'],
         link['vault_ref'], link['revision'], security.encrypt(cloud_duid),
         _cloud_hmac(cloud_duid), verified['display_name'], origin,
         console_id, principal.user_id, principal.user_id if is_admin else None, is_admin))
    if is_admin:
        conn.execute('update console_connection_configs set ps5_cloud_binding_id=%s where console_id=%s',
                     (row['id'], console_id))
    else:
        conn.execute('update consoles set owner_ps5_cloud_binding_id=%s where id=%s',
                     (row['id'], console_id))
        if c.get('owner_approved_at') is not None:
            conn.execute("update consoles set owner_review_status='changes_pending' where id=%s", (console_id,))
    audit_event(conn, 'console.cloud_binding_set' if is_admin else 'owner.cloud_binding_proposed',
                'consoles', console_id,
                details={'revision': row['revision'], 'origin': origin,
                         **({'trigger': trigger} if trigger else {})})
    if schedule_inventory_refresh:
        from .psapp_inventory import schedule_refresh
        schedule_refresh(conn, account_id, console_id)
    return cloud_binding_summary(conn, console_id)


def save_cloud_binding(console_id, account_id, option_id, confirmed, principal, *,
                       owner_user_id=None, agent_id=None):
    prepared = prepare_cloud_binding(
        console_id, account_id, option_id, confirmed,
        owner_user_id=owner_user_id, agent_id=agent_id,
    )
    try:
        with tx(principal.user_id) as conn:
            verified = verify_prepared_cloud_binding(
                conn, console_id, account_id, prepared,
                owner_user_id=owner_user_id, agent_id=agent_id,
                require_saved_connection=True,
            )
            return persist_verified_cloud_binding(
                conn, console_id, account_id, verified, principal,
                owner_user_id=owner_user_id, check_idle=True,
                schedule_inventory_refresh=True,
            )
    except (IntegrityError, DeadlockDetected, SerializationFailure):
        raise conflict('ps5_cloud_binding_conflict',
                       'Este PS5 Cloud já está vinculado a outro aparelho físico ou titular. Confira o cadastro.') from None


def _saved_remote_name(conn, console_id) -> tuple[str | None, str | None]:
    """Conta e nome do PS5 já salvo na conexão, quando o vínculo Cloud ainda pode ser completado sozinho."""
    row = one(conn, '''select s.psn_account_id account_id, s.display_name
        from consoles c
        join platforms p on p.id=c.platform_id
        join console_connection_configs cfg on cfg.console_id=c.id
        join ps5_console_selections s on s.id in (c.owner_ps5_selection_id, cfg.ps5_selection_id)
        where c.id=%s and p.code='PS5' and not c.is_published
          and c.owner_review_status is distinct from 'submitted'
          and s.console_id=c.id and s.invalidated_at is null
          and s.psn_account_id=coalesce(c.owner_requested_psn_account_id, cfg.psn_account_id)
          and s.physical_device_id=c.physical_device_id
          and s.owner_user_id is not distinct from c.owner_user_id
          and not exists(select 1 from ps5_cloud_bindings b
                         where b.console_id=c.id and b.invalidation_reason='manual_unlinked')
        order by (s.id=c.owner_ps5_selection_id) desc nulls last
        limit 1''', (console_id,))
    return (row['account_id'], row['display_name']) if row else (None, None)


def _sync_allowed(conn, console_id, explicit) -> tuple[str | None, str | None]:
    """PS5 salvo que o sync pode vincular agora; (None, None) quando não pode gravar nada."""
    from . import psapp_inventory
    if psapp_inventory.get_settings(conn).get('psapp_link_enabled') is not True:
        return None, None
    if cloud_binding_summary(conn, console_id)['status'] != 'missing':
        return None, None
    # Console já aprovado: gravar exige nova análise da equipe, então só com o clique do proprietário.
    if not explicit and one(conn, 'select 1 from consoles where id=%s and owner_approved_at is not null', (console_id,)):
        return None, None
    return _saved_remote_name(conn, console_id)


def sync_owner_cloud_binding(console_id, principal, *, explicit: bool = False) -> dict:
    """Card 525: grava o vínculo Cloud do PS5 já escolhido, sem exigir nova consulta na aba Conexão.

    Mesma regra de correspondência do formulário (card 350): nome igual e único, ou o mesmo aparelho já
    vinculado antes. Sem correspondência, ou se a consulta falhar, o vínculo continua faltando.
    Automático só antes da primeira aprovação; depois dela, apenas com confirmação explícita (`explicit`).
    """
    with tx() as conn:
        summary = cloud_binding_summary(conn, console_id)
        if not _table_exists(conn):
            return summary
        account_id, name = _sync_allowed(conn, console_id, explicit)
    if not account_id:
        return summary
    # Cada tentativa consulta a Sony duas vezes: limita para não cair no bloqueio temporário da PlayStation.
    try:
        security.rate_limit(f'ps5_cloud_sync:{"explicit" if explicit else "auto"}:{console_id}', 3 if explicit else 1, 60)
    except AppError:
        if explicit:
            raise
        return summary
    try:
        options = discovery.discover_cloud_options(console_id, account_id,
                                                   owner_user_id=principal.user_id)['options']
        usable = [o for o in options if o['option_id'] and not o['duplicate_name']]
        matches = [o for o in usable if o['name'].strip().casefold() == (name or '').strip().casefold()]
        if not matches:
            matches = [o for o in usable if o['previously_linked_on_hardware']]
        if len(matches) != 1:
            return summary
        prepared = prepare_cloud_binding(console_id, account_id, matches[0]['option_id'], True,
                                         owner_user_id=principal.user_id)
        with tx(principal.user_id) as conn:
            # Trava o console antes de reconferir: a consulta acima demora, e nesse intervalo o
            # proprietário pode ter enviado para análise, escolhido ou retirado o vínculo.
            verified = verify_prepared_cloud_binding(conn, console_id, account_id, prepared,
                                                     owner_user_id=principal.user_id)
            if _sync_allowed(conn, console_id, explicit) != (account_id, name):
                return cloud_binding_summary(conn, console_id)
            return persist_verified_cloud_binding(conn, console_id, account_id, verified, principal,
                                                  owner_user_id=principal.user_id,
                                                  trigger='explicit' if explicit else 'automatic')
    except (IntegrityError, DeadlockDetected, SerializationFailure):
        log.warning('Sync do vínculo Cloud em conflito no console %s', console_id)
        if explicit:
            raise conflict('ps5_cloud_binding_conflict',
                           'Este PS5 Cloud já está vinculado a outro aparelho físico ou titular. Confira o cadastro.') from None
        return summary
    except AppError as error:
        log.warning('Sync do vínculo Cloud falhou no console %s: %s', console_id, error.code)
        if explicit:
            raise
        return summary


def approve_owner_cloud_binding(conn, console_id, actor_user_id):
    """Aprova a proposta Cloud do proprietário durante /admin/owner-reviews/{cid}/approve."""
    if not _table_exists(conn):
        return None
    row = one(conn, '''select c.owner_ps5_cloud_binding_id, b.id binding_id, b.approved_at,
                       b.psn_account_id, cfg.method, cfg.psn_account_id cfg_psn
                       from consoles c
                       left join ps5_cloud_bindings b on b.id=c.owner_ps5_cloud_binding_id and b.invalidated_at is null
                       left join console_connection_configs cfg on cfg.console_id=c.id
                       where c.id=%s''', (console_id,))
    if not row or not row['binding_id']:
        return None
    if row['approved_at'] is None:
        conn.execute('''update ps5_cloud_bindings set approved_by=%s, approved_at=clock_timestamp()
                        where id=%s and approved_at is null and invalidated_at is null''',
                     (actor_user_id, row['binding_id']))
        audit_event(conn, 'owner.cloud_binding_approved', 'consoles', console_id)
    # Se a conexão do console já está aplicada na mesma conta PSN, ativa imediatamente.
    if row['method'] and row['method'] != 'unconfigured' and str(row['cfg_psn'] or '') == str(row['psn_account_id']):
        conn.execute('update console_connection_configs set ps5_cloud_binding_id=%s where console_id=%s',
                     (row['binding_id'], console_id))
    return row['binding_id']


def apply_approved_cloud_binding(conn, console_id):
    """Promove proposta Cloud aprovada para a configuração ativa no 'Aplicar e testar'."""
    if not _table_exists(conn):
        return
    row = one(conn, '''select b.id binding_id
                       from consoles c
                       join console_connection_configs cfg on cfg.console_id=c.id
                       join ps5_cloud_bindings b on b.id=c.owner_ps5_cloud_binding_id
                       where c.id=%s and b.invalidated_at is null and b.approved_at is not null
                         and b.console_id=c.id and b.psn_account_id=cfg.psn_account_id''', (console_id,))
    if row:
        conn.execute('update console_connection_configs set ps5_cloud_binding_id=%s where console_id=%s',
                     (row['binding_id'], console_id))


def remove_cloud_binding(console_id, reason, principal, *, owner_user_id=None):
    reason = (reason or '').strip()
    if len(reason) < 5:
        raise unprocessable('reason_required', 'Informe o motivo para remover o vínculo Cloud (mínimo 5 caracteres).')
    if owner_user_id is not None:
        with tx() as conn:
            owner_row = one(conn, 'select owner_user_id from consoles where id=%s and deleted_at is null', (console_id,))
            if not owner_row or str(owner_row['owner_user_id']) != str(owner_user_id):
                raise not_found()
    # R1: checa suspensão Cloud ativa tanto para admin quanto para proprietário.
    _check_no_active_suspension(None, console_id)
    with tx(principal.user_id) as conn:
        c = one(conn, '''select c.id, c.owner_user_id, c.owner_approved_at, c.owner_review_status
                         from consoles c where c.id=%s and c.deleted_at is null for update''', (console_id,))
        if not c or (owner_user_id is not None and str(c['owner_user_id']) != str(owner_user_id)):
            raise not_found()
        if owner_user_id is not None and c['owner_review_status'] == 'submitted':
            raise conflict('under_review', 'Console em análise: aguarde a equipe ou cancele o envio para editar.')
        from .connection_config import _ensure_idle
        from .psapp_flow import guard_console_change
        _ensure_idle(conn, console_id)
        guard_console_change(conn, console_id)
        updated = conn.execute('''update ps5_cloud_bindings
                                  set invalidated_at=clock_timestamp(), invalidation_reason='manual_unlinked'
                                  where console_id=%s and invalidated_at is null''', (console_id,)).rowcount
        if not updated:
            raise conflict('no_cloud_binding', 'Este console não possui vínculo Cloud ativo.')
        audit_event(conn, 'console.cloud_binding_removed', 'consoles', console_id, reason=reason)
        return cloud_binding_summary(conn, console_id)


def binding_for_dispatch(ref, announcement) -> dict | None:
    """Resolve envelope ps5_cloud_v1 para o agente. Sem rede na transação."""
    if getattr(ref, 'platform_code', None) != 'PS5':
        return None
    capabilities = announcement.get('capabilities') if isinstance(announcement, dict) else None
    if not isinstance(capabilities, list) or PS5_CLOUD_CAPABILITY not in capabilities:
        return None
    with tx() as conn:
        if not _table_exists(conn):
            return None
        row = one(conn, '''select b.id, b.console_id, b.physical_device_id, b.psn_account_id,
                           b.psapp_vault_ref, b.cloud_duid_enc, b.revision,
                           a.account_id, l.confirmed_account_id
                           from consoles c
                           join platforms p on p.id=c.platform_id
                           join console_connection_configs cfg on cfg.console_id=c.id
                           join ps5_cloud_bindings b on b.id=cfg.ps5_cloud_binding_id
                           join psn_accounts a on a.id=b.psn_account_id
                           join psapp_links l on l.psn_account_id=a.id
                           where c.id=%s and c.deleted_at is null and p.code='PS5'
                             and b.console_id=c.id and b.physical_device_id=c.physical_device_id
                             and b.owner_user_id is not distinct from c.owner_user_id
                             and b.invalidated_at is null and b.approved_at is not null
                             and cfg.psn_account_id=a.id
                             and a.agent_id=cfg.agent_id and a.status='linked'
                             and a.account_id is not null and a.agent_action is null
                             and l.state='active' and not l.cleanup_pending
                             and l.vault_ref=b.psapp_vault_ref''', (ref.console_id,))
        if not row:
            log.warning('preparo_ps5_sem_vinculo_cloud console_id=%s', ref.console_id)
            return None
        try:
            if normalize_account(row['account_id']) != normalize_account(row['confirmed_account_id']):
                raise ValueError()
            duid = security.decrypt(row['cloud_duid_enc'])
            if not isinstance(duid, str) or CLOUD_DUID_RE.fullmatch(duid) is None:
                raise ValueError()
        except Exception:
            log.warning('ps5_cloud_vinculo_invalido console_id=%s', ref.console_id)
            return None
        return {
            'contract': PS5_CLOUD_CAPABILITY,
            'console_id': str(row['console_id']),
            'physical_device_id': str(row['physical_device_id']),
            'psn_account_id': str(row['psn_account_id']),
            'vault_ref': str(row['psapp_vault_ref']),
            'cloud_duid': duid,
            'binding_id': str(row['id']),
            'revision': int(row['revision']),
        }


def require_publish_cloud_binding(conn, console_id, *, owner=False) -> None:
    """D4: bloqueia publicação de PS5 sem vínculo Cloud ativo quando psapp_link_enabled=True."""
    if get_settings(conn).get('psapp_link_enabled') is not True:
        return
    if not _table_exists(conn):
        return
    row = one(conn, '''select p.code platform_code, cfg.method, cfg.ps5_cloud_binding_id,
                       b.id valid_binding
                       from consoles c join platforms p on p.id=c.platform_id
                       left join console_connection_configs cfg on cfg.console_id=c.id
                       left join ps5_cloud_bindings b on b.id=cfg.ps5_cloud_binding_id
                         and b.console_id=c.id and b.invalidated_at is null and b.approved_at is not null
                       where c.id=%s''', (console_id,))
    if not row or row['platform_code'] != 'PS5' or row['method'] in (None, 'unconfigured', 'simulated'):
        return
    if not row['valid_binding']:
        log.warning('publicacao_ps5_sem_vinculo_cloud console_id=%s', console_id)
        where = '"Conexão e transmissão"'
        if owner:
            raise conflict('ps5_cloud_binding_required',
                           f'Publicação bloqueada: confirme o vínculo Cloud do PS5 em {where} e aguarde a aprovação da equipe antes de publicar.')
        raise conflict('ps5_cloud_binding_required',
                       f'Publicação bloqueada: conclua o vínculo Cloud do PS5 em {where} antes de publicar.')


_DB_ORPHAN_FROM_WHERE = '''
    from ps5_cloud_bindings b
    join consoles c on c.id=b.console_id
    left join console_connection_configs cfg on cfg.console_id=c.id
    left join psapp_links l on l.psn_account_id=b.psn_account_id
    where b.invalidated_at is null
      and coalesce(cfg.agent_id, c.owner_onboarding_agent_id)=%s
      and (c.deleted_at is not null
           or l.state is distinct from 'active'
           or coalesce(l.cleanup_pending, false)
           or (b.approved_at is null and c.owner_ps5_cloud_binding_id is distinct from b.id)
           or (b.approved_at is not null and cfg.ps5_cloud_binding_id is distinct from b.id
               and c.owner_ps5_cloud_binding_id is distinct from b.id))
'''


def list_orphans(agent_id) -> dict:
    """Lista entradas órfãs no config.json do agente e propostas/vínculos órfãos no banco."""
    with tx() as conn:
        agent = one(conn, '''select id, name, endpoint_url, outbound_token_enc, is_simulated
                             from console_agents where id=%s''', (agent_id,))
        if not agent:
            raise not_found('Agente não encontrado.')
        if agent['is_simulated'] or not agent['endpoint_url'] or not agent['outbound_token_enc']:
            return {'agent_online': False, 'agent_supports_cloud_v1': False, 'orphans': [], 'legacy_in_use': []}
        target = agent['endpoint_url'].rstrip('/'), security.decrypt(agent['outbound_token_enc'])
        consoles = all_(conn, '''select c.id, c.code, c.name, c.deleted_at,
                                 cfg.console_identifier, cfg.ps5_cloud_binding_id,
                                 coalesce(cfg.agent_id, c.owner_onboarding_agent_id) agent_id
                                 from consoles c left join console_connection_configs cfg on cfg.console_id=c.id
                                 where cfg.agent_id=%s or c.owner_onboarding_agent_id=%s''', (agent_id, agent_id))
        db_orphans = []
        if _table_exists(conn):
            rows = all_(conn, '''select b.id, b.console_id, b.display_name, b.confirmed_at, b.approved_at,
                                 c.code console_code, c.name console_name, c.deleted_at,
                                 l.state psapp_state, l.cleanup_pending ''' + _DB_ORPHAN_FROM_WHERE, (agent_id,))
            for r in rows:
                reason = ('Console excluído no painel' if r['deleted_at']
                          else 'Vínculo do PlayStation App revogado ou incompleto'
                          if r['psapp_state'] != 'active' or r['cleanup_pending']
                          else 'Registro Cloud sem referência ativa no console')
                db_orphans.append({
                    'source': 'db_binding',
                    'key': str(r['id']),
                    'label': f"{r['console_code']} ({r['display_name'] or 'PS5'})",
                    'reason_code': 'db_orphan',
                    'reason': reason,
                    'has_other_fields': False,
                    'suspension_active': False,
                })

    agent_online = False
    supports_v1 = False
    legacy = []
    try:
        announcement = discovery._agent_request(target, '/', 'GET')
        agent_online = True
        capabilities = announcement.get('capabilities') if isinstance(announcement, dict) else []
        supports_v1 = isinstance(capabilities, list) and PS5_CLOUD_CAPABILITY in capabilities
        if supports_v1:
            resp = discovery._agent_request(target, '/v1/cloud-bindings/legacy', 'GET')
            legacy = resp.get('entries') if isinstance(resp.get('entries'), list) else []
    except Exception:
        log.warning('ps5_cloud_orfaos_agente_indisponivel agent_id=%s', agent_id)

    active_by_key: dict[str, dict] = {}
    deleted_by_key: dict[str, dict] = {}
    for c in consoles:
        bucket = deleted_by_key if c['deleted_at'] else active_by_key
        for k in (str(c['id']), c['code'], (c.get('console_identifier') or '').strip()):
            if k:
                bucket[k] = c

    orphans = list(db_orphans)
    legacy_in_use = []
    for item in legacy:
        key = str(item.get('key') or '')
        if not key:
            continue
        active = active_by_key.get(key)
        deleted = deleted_by_key.get(key)
        if active and active.get('ps5_cloud_binding_id'):
            orphans.append({
                'source': 'agent_config',
                'key': key,
                'label': f"{key} ({active['name']})",
                'reason_code': 'superseded_by_db',
                'reason': 'Vínculo legado no config.json já substituído pelo vínculo automático no banco.',
                'has_other_fields': bool(item.get('has_other_fields')),
                'suspension_active': bool(item.get('suspension_active')),
            })
        elif active:
            legacy_in_use.append({
                'source': 'agent_config',
                'key': key,
                'label': f"{key} ({active['name']})",
                'console_id': str(active['id']),
                'reason_code': 'active_legacy_only',
                'reason': 'Entrada manual no config.json ainda em uso (console sem vínculo automático no banco).',
                'has_other_fields': bool(item.get('has_other_fields')),
                'suspension_active': bool(item.get('suspension_active')),
            })
        elif deleted:
            orphans.append({
                'source': 'agent_config',
                'key': key,
                'label': f"{key} ({deleted['name']})",
                'reason_code': 'console_deleted',
                'reason': 'Console excluído no painel.',
                'has_other_fields': bool(item.get('has_other_fields')),
                'suspension_active': bool(item.get('suspension_active')),
            })
        else:
            orphans.append({
                'source': 'agent_config',
                'key': key,
                'label': key,
                'reason_code': 'unknown_console',
                'reason': 'Chave não corresponde a nenhum console ativo deste agente (possível renomeação ou recriação).',
                'has_other_fields': bool(item.get('has_other_fields')),
                'suspension_active': bool(item.get('suspension_active')),
            })

    return {
        'agent_online': agent_online,
        'agent_supports_cloud_v1': supports_v1,
        'orphans': orphans,
        'legacy_in_use': legacy_in_use,
    }


def remove_orphan(agent_id, source: str, key: str, confirm_key: str, reason: str, principal) -> dict:
    reason = (reason or '').strip()
    if len(reason) < 10:
        raise unprocessable('reason_required', 'Informe o motivo da remoção (mínimo 10 caracteres).')
    if not key or key != confirm_key:
        raise unprocessable('confirmation_required', 'Digite exatamente a chave da entrada para confirmar a remoção.')
    if source == 'db_binding':
        try:
            uuid.UUID(str(key))
        except ValueError:
            raise not_found('Vínculo órfão não encontrado.') from None
        with tx() as conn:
            if not _table_exists(conn):
                raise not_found('Vínculo não encontrado.')
            orphan = one(conn, 'select b.id, b.console_id, c.deleted_at ' + _DB_ORPHAN_FROM_WHERE + ' and b.id=%s',
                         (agent_id, key))
            if not orphan:
                existing = one(conn, '''select b.id, coalesce(cfg.agent_id, c.owner_onboarding_agent_id) agent_id
                                        from ps5_cloud_bindings b
                                        join consoles c on c.id=b.console_id
                                        left join console_connection_configs cfg on cfg.console_id=c.id
                                        where b.id=%s and b.invalidated_at is null''', (key,))
                if existing and str(existing['agent_id']) == str(agent_id):
                    raise conflict('not_an_orphan', 'Este vínculo Cloud está ativo e não é uma entrada órfã.')
                raise not_found('Vínculo órfão não encontrado para este agente.')
        if not orphan['deleted_at']:
            _check_no_active_suspension(None, orphan['console_id'])
        with tx(principal.user_id) as conn:
            row = one(conn, 'select b.id, b.console_id ' + _DB_ORPHAN_FROM_WHERE + ' and b.id=%s for update of b',
                      (agent_id, key))
            if not row:
                raise conflict('not_an_orphan', 'O estado do vínculo mudou; consulte os órfãos novamente.')
            conn.execute('''update ps5_cloud_bindings
                            set invalidated_at=clock_timestamp(), invalidation_reason='orphan_cleaned'
                            where id=%s''', (key,))
            audit_event(conn, 'console.cloud_orphan_removed', 'ps5_cloud_bindings', key,
                        reason=reason, details={'source': 'db_binding', 'agent_id': str(agent_id),
                                                'console_id': str(row['console_id'])})
        return {'ok': True, 'source': 'db_binding', 'key': key}

    if source != 'agent_config':
        raise unprocessable('invalid_source', 'Origem de entrada órfã inválida.')

    with tx() as conn:
        target = discovery._agent_target(conn, agent_id)
    try:
        result = discovery._agent_request(target, '/v1/cloud-bindings/legacy/remove', 'POST',
                                          {'key': key, 'confirm_key': confirm_key})
    except Exception as exc:
        status = getattr(getattr(exc, 'response', None), 'status_code', None)
        body = {}
        try:
            body = exc.response.json() if getattr(exc, 'response', None) is not None else {}
        except Exception:
            body = {}
        if status == 409:
            raise conflict(str(body.get('code') or 'orphan_busy'),
                           str(body.get('message') or 'Não foi possível remover a entrada agora.')) from None
        if status == 404:
            raise not_found(str(body.get('message') or 'Entrada não encontrada no config.json.')) from None
        raise AppError(502, 'agent_orphan_remove_failed', 'O agente não confirmou a remoção da entrada órfã.') from None

    with tx(principal.user_id) as conn:
        audit_event(conn, 'agent.cloud_orphan_removed', 'console_agents', agent_id, reason=reason,
                    details={'source': 'agent_config', 'key': key,
                             'removed_section': bool(result.get('removed_section'))})
    return {'ok': True, 'source': 'agent_config', 'key': key, 'removed_section': bool(result.get('removed_section'))}
