"""Seleção privada PS5. Sem endpoints, aplicação de conexão ou acesso Sony.

O chamador deve autorizar o papel e o destino; proprietário usa apenas proposal.
physical_device_id vem exclusivamente do inventário já conferido. Não unimos
cadastros por nome, conta ou config local; divergências exigem conferência física.
"""
from psycopg import IntegrityError
from psycopg.errors import DeadlockDetected, SerializationFailure

from ..core import security
from ..core.db import one, tx
from ..core.errors import conflict
from .ps5_discovery import resolve_option


def persist_selection(option_id, console_id, account_id, *, destination='proposal',
                      owner_user_id=None, conn=None):
    """Persiste e referencia uma opção na mesma transação que a resolve.

    Retorna apenas referência opaca/revisão. Inventário Sony deve ser revalidado
    antes da aplicação (etapa 4); esta função não aplica nem habilita a rota.
    """
    if destination not in ('configuration', 'proposal'):
        raise ValueError('Destino de seleção inválido.')
    if conn is None:
        with tx() as current:
            return persist_selection(option_id, console_id, account_id, destination=destination,
                                     owner_user_id=owner_user_id, conn=current)
    try:
        # Savepoint também protege o chamador que captura AppError e continua.
        with conn.transaction():
            option = resolve_option(option_id, console_id, account_id,
                                    owner_user_id=owner_user_id, conn=conn, details=True)
            return persist_resolved_selection(option['duid'], console_id, account_id,
                                              display_name=option['display_name'], destination=destination, conn=conn)
    except (IntegrityError, DeadlockDetected, SerializationFailure):
        raise conflict('ps5_selection_conflict',
                       'Seleção incompatível com o cadastro físico ou titular. Confira o vínculo do aparelho.') from None


def persist_resolved_selection(duid, console_id, account_id, *, destination, conn, display_name=None):
    """Interno: identidade resolvida/revalidada na mesma transação pelo serviço.

    Não aceita payload de rota; constraints continuam validando físico/titular/conta.
    """
    if destination not in ('configuration', 'proposal'):
        raise ValueError('Destino de seleção inválido.')
    try:
        with conn.transaction():
            c = one(conn, 'select physical_device_id, owner_user_id from consoles where id=%s for update', (console_id,))
            from .psapp_flow import guard_console_change
            guard_console_change(conn, console_id)
            conn.execute('''update ps5_console_selections set invalidated_at=clock_timestamp()
                            where console_id=%s and invalidated_at is null''', (console_id,))
            row = one(conn, '''insert into ps5_console_selections
                (console_id, psn_account_id, physical_device_id, owner_user_id,
                 device_identity_enc, device_hmac, display_name, origin, revision)
                values (%s,%s,%s,%s,%s,%s,%s,'psn_discovery_v1',
                        (select coalesce(max(revision),0)+1 from ps5_console_selections where console_id=%s))
                returning id, revision''',
                (console_id, account_id, c['physical_device_id'], c['owner_user_id'],
                 security.encrypt(duid), security.hmac_hex('ps5-remoteplay-device-v1', duid), display_name, console_id))
            if destination == 'configuration':
                conn.execute('update console_connection_configs set ps5_selection_id=%s where console_id=%s',
                             (row['id'], console_id))
            else:
                conn.execute('update consoles set owner_ps5_selection_id=%s where id=%s', (row['id'], console_id))
            from .psapp_inventory import schedule_refresh
            schedule_refresh(conn, account_id, console_id)
    except (IntegrityError, DeadlockDetected, SerializationFailure):
        raise conflict('ps5_selection_conflict',
                       'Seleção incompatível com o cadastro físico ou titular. Confira o vínculo do aparelho.') from None
    return {'selection_id': row['id'], 'revision': row['revision']}


def selection_summary(conn, console_id, selection_id, account_id):
    """Projeção mínima para rotas que já autorizaram o acesso ao cadastro."""
    if not selection_id or not account_id:
        return {}
    row = one(conn, '''select s.id, s.display_name from ps5_console_selections s
        join consoles c on c.id=s.console_id
        join psn_accounts a on a.id=s.psn_account_id
        where s.id=%s and s.console_id=%s and s.psn_account_id=%s
          and s.invalidated_at is null and c.deleted_at is null
          and s.physical_device_id=c.physical_device_id
          and s.owner_user_id is not distinct from c.owner_user_id
          and a.owner_user_id is not distinct from c.owner_user_id
          and a.status='linked' and a.agent_action is null''', (selection_id, console_id, account_id))
    return {'ps5_selection_id': row['id'], 'ps5_display_name': row['display_name']} if row else {}
