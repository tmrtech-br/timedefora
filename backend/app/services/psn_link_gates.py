"""Cards 386/387: etapas do vínculo PSN completo (Conta Sony testada, PlayStation App e consulta PS5).

O servidor é a autoridade: a tela só reflete estas regras. A consulta PS5 bem-sucedida fica registrada
na auditoria (evento `psn.ps5_queried`) e só vale se for posterior ao último teste do login Sony e ao
último vínculo do PlayStation App; um novo login ou novo vínculo exige nova consulta.
"""
from ..core.db import audit_event, one
from ..core.errors import conflict, not_found

QUERY_ACTION = 'psn.ps5_queried'
DISABLED_MESSAGE = 'Esta conta PSN está desativada. Para voltar a usá-la, é preciso reativar a conta.'


def require_not_disabled(conn, account_id) -> None:
    if one(conn, "select 1 from psn_accounts where id=%s and status='disabled'", (account_id,)):
        raise conflict('account_disabled', DISABLED_MESSAGE)


def app_link_required(conn) -> bool:
    from . import psapp_inventory
    return psapp_inventory.get_settings(conn).get('psapp_link_enabled') is True


def sony_tested(conn, account_id) -> bool:
    return bool(one(conn, "select 1 from psn_accounts where id=%s and status='linked' and sony_tested_at is not null", (account_id,)))


def app_active(conn, account_id) -> bool:
    return bool(one(conn, "select 1 from psapp_links where psn_account_id=%s and state='active' and not cleanup_pending", (account_id,)))


def require_query_ready(conn, account_id) -> None:
    """Consultar PS5 só depois do login Sony testado e, com o recurso ligado, do PlayStation App vinculado."""
    if not one(conn, 'select 1 from psn_accounts where id=%s', (account_id,)):
        raise not_found('Conta PSN não encontrada.')
    if one(conn, 'select 1 from psn_accounts where id=%s and multiplayer_guest', (account_id,)):
        raise not_found('Conta PSN não encontrada.')
    require_not_disabled(conn, account_id)
    if not sony_tested(conn, account_id):
        raise conflict('sony_not_tested', 'Conclua e teste o login Sony da conta antes de consultar o PS5.')
    if app_link_required(conn) and not app_active(conn, account_id):
        raise conflict('psapp_not_linked', 'Vincule o PlayStation App à conta antes de consultar o PS5.')


def record_ps5_query(conn, account_id) -> None:
    audit_event(conn, QUERY_ACTION, 'psn_accounts', account_id)


def ps5_query_ok(conn, account_id) -> bool:
    """Existe consulta PS5 bem-sucedida posterior ao último teste Sony e ao último vínculo do App."""
    return bool(one(conn, '''
        select 1 from psn_accounts a left join psapp_links l on l.psn_account_id=a.id
        where a.id=%s and a.status='linked' and a.sony_tested_at is not null
          and exists(select 1 from audit_logs g where g.action=%s and g.table_name='psn_accounts' and g.record_id=a.id::text
                     and g.occurred_at >= greatest(a.sony_tested_at, coalesce(l.confirmed_at, '-infinity'::timestamptz)))
    ''', (account_id, QUERY_ACTION)))


def account_flags(conn, account_id) -> dict:
    """Estado do vínculo completo para listas e telas."""
    sony = sony_tested(conn, account_id)
    app_needed = app_link_required(conn)
    app = app_active(conn, account_id) if sony else False
    queried = bool(sony and (app or not app_needed) and ps5_query_ok(conn, account_id))
    return {'sony_tested': sony, 'app_active': app, 'ps5_queried': queried}


def recorded_sql(account_alias: str, link_alias: str) -> str:
    """Fragmento SQL (coluna `ps5_query_recorded`) para listas; `finish_rows` aplica o restante da regra."""
    return f"""exists(select 1 from audit_logs g where g.action='{QUERY_ACTION}' and g.table_name='psn_accounts'
                 and g.record_id={account_alias}.id::text and {account_alias}.sony_tested_at is not null
                 and g.occurred_at >= greatest({account_alias}.sony_tested_at, coalesce({link_alias}.confirmed_at, '-infinity'::timestamptz)))
               ps5_query_recorded"""


def finish_rows(conn, rows: list[dict]) -> list[dict]:
    """Converte `ps5_query_recorded` em `ps5_queried`, exigindo Sony testada e, se ligado, o App ativo."""
    needed = app_link_required(conn)
    for row in rows:
        recorded = row.pop('ps5_query_recorded', False)
        if row.get('status') == 'disabled':   # o teste antigo não vale: nada aparece como concluído
            row['sony_tested'] = False
        app_ok = row.get('app_link_status') == 'active' and not row.get('app_link_cleanup_pending')
        row['ps5_queried'] = bool(recorded and row.get('sony_tested') and row.get('status') == 'linked' and (app_ok or not needed))
    return rows
