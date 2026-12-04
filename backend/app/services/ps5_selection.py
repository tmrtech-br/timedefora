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
            duid = resolve_option(option_id, console_id, account_id,
                                  owner_user_id=owner_user_id, conn=conn)
            return persist_resolved_selection(duid, console_id, account_id,
                                              destination=destination, conn=conn)
    except (IntegrityError, DeadlockDetected, SerializationFailure):
        raise conflict('ps5_selection_conflict',
                       'Seleção incompatível com o cadastro físico ou titular. Confira o vínculo do aparelho.') from None


def persist_resolved_selection(duid, console_id, account_id, *, destination, conn):
    """Interno: identidade resolvida/revalidada na mesma transação pelo serviço.

    Não aceita payload de rota; constraints continuam validando físico/titular/conta.
    """
    if destination not in ('configuration', 'proposal'):
        raise ValueError('Destino de seleção inválido.')
    try:
        with conn.transaction():
            c = one(conn, 'select physical_device_id, owner_user_id from consoles where id=%s', (console_id,))
            conn.execute('''update ps5_console_selections set invalidated_at=clock_timestamp()
                            where console_id=%s and invalidated_at is null''', (console_id,))
            row = one(conn, '''insert into ps5_console_selections
                (console_id, psn_account_id, physical_device_id, owner_user_id,
                 device_identity_enc, device_hmac, origin, revision)
                values (%s,%s,%s,%s,%s,%s,'psn_discovery_v1',
                        (select coalesce(max(revision),0)+1 from ps5_console_selections where console_id=%s))
                returning id, revision''',
                (console_id, account_id, c['physical_device_id'], c['owner_user_id'],
                 security.encrypt(duid), security.hmac_hex('ps5-remoteplay-device-v1', duid), console_id))
            if destination == 'configuration':
                conn.execute('update console_connection_configs set ps5_selection_id=%s where console_id=%s',
                             (row['id'], console_id))
            else:
                conn.execute('update consoles set owner_ps5_selection_id=%s where id=%s', (row['id'], console_id))
    except (IntegrityError, DeadlockDetected, SerializationFailure):
        raise conflict('ps5_selection_conflict',
                       'Seleção incompatível com o cadastro físico ou titular. Confira o vínculo do aparelho.') from None
    return {'selection_id': row['id'], 'revision': row['revision']}
