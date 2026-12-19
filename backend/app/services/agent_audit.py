"""Auditoria operacional sem contexto pessoal, payload do agente ou mensagens livres."""
from psycopg.types.json import Jsonb


def record(conn, action, table, record_id, *, console_id, slug='', reservation_id='', session_id='', once=False, reason=''):
    if not slug and reservation_id:
        row = conn.execute('''select g.slug from reservations r join games g on g.id=r.game_id
                              where r.id=%s''', (reservation_id,)).fetchone()
        slug = row['slug'] if row else ''
    details = {'console_id': str(console_id), 'slug': str(slug or ''),
               'reservation': str(reservation_id or '')[:8], 'session': str(session_id or '')[:8]}
    if reason:
        details['reason'] = reason
    # Preparação/sessão é bloqueada pelo chamador. Polling só gera início e resultado final.
    # once=True vale por motivo: uma falha anterior não esconde um motivo novo.
    conn.execute("""insert into audit_logs(source, action, table_name, record_id, details)
                    select 'app', %s, %s, %s, %s
                    where not %s or not exists (
                        select 1 from audit_logs where source='app' and action=%s
                        and table_name=%s and record_id=%s
                        and coalesce(details->>'reason','')=%s)""",
                 (action, table, str(record_id), Jsonb(details), once, action, table, str(record_id), reason))
