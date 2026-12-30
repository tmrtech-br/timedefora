"""Card 610: solta nome público e vínculo Google de uma conta excluída pelo admin.

A linha do usuário fica (e-mail, nome completo, reservas, pagamentos e auditoria); o e-mail já é
liberado pelo índice parcial `users_email_uq`. A exclusão feita pelo próprio titular (LGPD) não passa
por aqui: ela anonimiza a linha e mantém o bloqueio de e-mail (MEL-0105).
"""
from uuid import uuid4

from ..core import timeutil


def free_username(conn) -> str:
    while True:
        marker = 'removido_' + uuid4().hex[:15]
        if not conn.execute('select 1 from users where lower(username)=%s', (marker,)).fetchone():
            return marker


def unlink_google(conn, user_id: str) -> None:
    conn.execute("""update linked_accounts set unlinked_at=%s
                    where user_id=%s and provider='google' and unlinked_at is null""", (timeutil.now(), user_id))
