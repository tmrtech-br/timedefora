"""Card 610: ajuste das contas excluídas pelo admin ANTES da correção (nome e Google ainda presos).

    python -m app.release_deleted_identities           # simulação: só lista o que mudaria
    python -m app.release_deleted_identities --apply   # aplica (fazer backup antes)

Idempotente: depois de aplicado, não sobra nada para listar. Não toca em contas ativas nem nas
excluídas pelo próprio titular (status 'deleted', já anonimizadas).
"""
import argparse

from .core.db import audit_event, tx
from .services.deleted_identity import free_username, unlink_google

PENDING = r"""
    select u.id, u.username,
           (select count(*) from linked_accounts l
             where l.user_id=u.id and l.provider='google' and l.unlinked_at is null) google_links
      from users u
     where u.deleted_at is not null and u.status<>'deleted'
       and (u.username !~ '^removido_[0-9a-f]{15}$'
            or exists (select 1 from linked_accounts l
                        where l.user_id=u.id and l.provider='google' and l.unlinked_at is null))
     order by u.deleted_at, u.id
       for update of u
"""


def release_deleted_identities(apply: bool = False) -> list[dict]:
    with tx() as conn:
        rows = conn.execute(PENDING).fetchall()
        for row in rows if apply else ():
            # O gatilho deletion_user_guard só aceita alterar conta excluída sem senha e suspensa.
            conn.execute("update users set username=%s, password_hash=null, status='suspended' where id=%s",
                         (free_username(conn), row['id']))
            unlink_google(conn, row['id'])
            audit_event(conn, 'user.identity_released', 'users', row['id'], reason='card 610')
    return [{'user_id': str(r['id']), 'username': r['username'], 'google_links': r['google_links']} for r in rows]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--apply', action='store_true', help='grava as mudanças (sem isso, só simula)')
    apply = parser.parse_args().apply
    rows = release_deleted_identities(apply)
    for r in rows:
        print(f"{r['user_id']}  nome={r['username']}  vinculos_google={r['google_links']}")
    if rows:
        print('Cada conta listada perde o nome público, o vínculo Google e o hash de senha (sem volta).')
        print('Guarde esta saída junto do backup; não cole em card ou PR.')
    print(f"{len(rows)} conta(s) {'ajustada(s)' if apply else 'a ajustar (simulação, nada foi gravado)'}.")


if __name__ == '__main__':
    main()
