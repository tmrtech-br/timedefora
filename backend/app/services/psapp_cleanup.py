"""Card 513: conta excluída ou sem console não pode deixar o token do PlayStation App no agente.

A pendência fica em global_settings (`_psapp_cleanup:<conta>`) porque psapp_links some junto com a conta.
O worker repete até o agente confirmar (`purged`). Só identificadores; nunca credenciais.
"""
import logging
from datetime import datetime, timedelta

from psycopg.types.json import Jsonb

from ..core import timeutil
from ..core.db import all_, audit_event, one, tx
from ..core.errors import AppError

log = logging.getLogger(__name__)
PREFIX = '_psapp_cleanup:'
RETRY_SECONDS, RETRY_MAX_SECONDS, BATCH = 60, 3600, 5


def entry(agent_id, attempts=0, retry_at=None):
    return Jsonb({'agent_id': str(agent_id), 'attempts': attempts,
                  'retry_at': retry_at.isoformat() if retry_at else None})


def pending(conn, account_id) -> bool:
    return bool(one(conn, 'select 1 from global_settings where key=%s', (PREFIX + str(account_id),)))


def linked_accounts(conn, console_id) -> set:
    """Contas PSN que este console usa agora (chamar ANTES de desvincular)."""
    rows = all_(conn, '''
        select cfg.psn_account_id id from console_connection_configs cfg where cfg.console_id=%s
        union select c.owner_requested_psn_account_id from consoles c where c.id=%s
        union select p.psn_account_id from console_profiles p join consoles c
            on c.physical_device_id=p.physical_device_id where c.id=%s and p.is_current''',
                (console_id, console_id, console_id))
    return {row['id'] for row in rows if row['id']}


def release_unused(conn, account_ids) -> None:
    """Depois de desvincular: a conta que ficou sem nenhum console perde o vínculo PS App."""
    for account_id in account_ids:
        if account_id and not one(conn, '''select 1 where
                exists(select 1 from consoles c left join console_connection_configs cfg on cfg.console_id=c.id
                    where c.deleted_at is null and (c.owner_requested_psn_account_id=%s or cfg.psn_account_id=%s))
                or exists(select 1 from console_profiles p join consoles c
                    on c.physical_device_id=p.physical_device_id
                    where c.deleted_at is null and p.psn_account_id=%s and p.is_current)''',
                                   (account_id, account_id, account_id)):
            schedule(conn, account_id)


def schedule(conn, account_id) -> None:
    """Bloqueia o uso na hora e enfileira a remoção no agente, na transação do chamador."""
    row = one(conn, '''select a.agent_id from psn_accounts a join psapp_links l on l.psn_account_id=a.id
                       where a.id=%s for update of l''', (account_id,))
    if not row or row['agent_id'] is None:     # sem vínculo ou sem agente não há token guardado
        return
    conn.execute('''update psapp_links set state='revoked', revoked_at=coalesce(revoked_at, clock_timestamp()),
        cleanup_pending=true, cleanup_vault_ref=coalesce(cleanup_vault_ref, vault_ref, gen_random_uuid()),
        vault_ref=null, revision=revision+1, updated_at=clock_timestamp() where psn_account_id=%s''', (account_id,))
    conn.execute('''update ps_app_link_authorizations set consumed_at=clock_timestamp()
                    where psn_account_id=%s and consumed_at is null''', (account_id,))
    conn.execute('''insert into global_settings(key,value) values (%s,%s)
                    on conflict(key) do update set value=excluded.value''',
                 (PREFIX + str(account_id), entry(row['agent_id'])))
    audit_event(conn, 'psn.app_link.cleanup_scheduled', 'psn_accounts', account_id)


def _claim() -> list:
    from ..routers.psn_accounts import _agent_target
    now, claimed = timeutil.now(), []
    with tx() as conn:
        rows = all_(conn, '''select key, value from global_settings where key like %s
                             order by key for update skip locked''', (PREFIX.replace('_', '\\_') + '%',))
        for row in rows:
            account_id, value = row['key'][len(PREFIX):], row['value']
            if value.get('retry_at') and datetime.fromisoformat(value['retry_at']) > now:
                continue
            # Um vínculo ativo gravou credenciais novas: a pendência antiga não pode apagá-las.
            if one(conn, "select 1 from psapp_links where psn_account_id=%s and state='active'", (account_id,)):
                conn.execute('delete from global_settings where key=%s', (row['key'],))
                continue
            attempts = value.get('attempts', 0) + 1
            delay = min(RETRY_SECONDS * 2 ** min(attempts - 1, 10), RETRY_MAX_SECONDS)
            conn.execute('update global_settings set value=%s where key=%s',
                         (entry(value['agent_id'], attempts, now + timedelta(seconds=delay)), row['key']))
            try:
                claimed.append((account_id, _agent_target(conn, {'agent_id': value['agent_id'], 'id': account_id})))
            except AppError as error:
                log.warning('psapp_limpeza_pendente motivo=%s', error.code)
            if len(claimed) >= BATCH:
                break
    return claimed


def run() -> int:
    """Manda o agente apagar os tokens pendentes. Devolve quantos foram confirmados."""
    from ..routers import psn_accounts
    done = 0
    for account_id, target in _claim():
        try:
            receipt = psn_accounts._send_agent(target, '/app-link/purge', None)
        except Exception as error:
            log.warning('psapp_limpeza_falhou tipo=%s', type(error).__name__)
            continue
        if receipt.get('purged') is not True:
            log.warning('psapp_limpeza_sem_recibo')
            continue
        with tx() as conn:
            conn.execute('delete from global_settings where key=%s', (PREFIX + account_id,))
            conn.execute('''update psapp_links set cleanup_pending=false, cleanup_vault_ref=null,
                revision=revision+1, updated_at=clock_timestamp()
                where psn_account_id=%s and cleanup_pending and state<>'active' ''', (account_id,))
            audit_event(conn, 'psn.app_link.token_removed', 'psn_accounts', account_id)
        done += 1
    return done
