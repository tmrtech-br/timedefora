"""Reconhecimento exigido apenas para novas ofertas, nunca para reservas existentes."""
from ..core import timeutil
from ..core.errors import conflict


def recognized_sql(console='a.console_id', game='a.game_id') -> str:
    """Expressões SQL internas, nunca entrada do usuário; aprovação é por console/jogo."""
    return f"""(exists (select 1 from console_connection_configs recognition_cfg
                       where recognition_cfg.console_id={console} and recognition_cfg.method='simulated')
                or exists (select 1 from game_launch_scripts recognition
                           where recognition.console_id={console} and recognition.game_id={game}
                             and recognition.title_id is not null
                             and recognition.detection_approved_at is not null))"""


def publication_games(conn, console_id) -> dict:
    rows = conn.execute(f'''select distinct g.id game_id, g.title, {recognized_sql()} offered
        from console_game_assignments a join games g on g.id=a.game_id
        where a.console_id=%s and a.status='active' and a.ends_at>%s
          and g.status='published' and g.deleted_at is null order by g.title, g.id''',
                        (console_id, timeutil.now())).fetchall()
    return {'offered_count': sum(bool(r['offered']) for r in rows),
            'excluded_games': [{'game_id': str(r['game_id']), 'title': r['title']} for r in rows if not r['offered']]}


def lock_recognition(conn, console_ids) -> None:
    """Consoles já travados: mantém método e reconhecimentos estáveis até COMMIT.

    FOR SHARE também impede exclusão/reprovação/troca de código concorrente,
    sem inverter a ordem de travas do aparelho físico nas rotas de reconhecimento.
    Uma inserção sem linha anterior só pode habilitar uma oferta antes inexistente.
    """
    ids = list(console_ids)
    if not ids:
        return
    conn.execute('''select console_id from console_connection_configs where console_id = any(%s)
                    order by console_id for share''', (ids,)).fetchall()
    conn.execute('''select console_id, game_id from game_launch_scripts where console_id = any(%s)
                    order by console_id, game_id for share''', (ids,)).fetchall()


def require_publishable(conn, console_id) -> None:
    """Chamado com o console travado, na transação que grava a publicação.

    Não se aplica a pagamento, preparação ou início de reservas já criadas.
    """
    lock_recognition(conn, [console_id])
    cfg = conn.execute('select method from console_connection_configs where console_id=%s', (console_id,)).fetchone()
    if cfg and cfg['method'] == 'simulated':
        return
    if not publication_games(conn, console_id)['offered_count']:
        raise conflict('no_recognized_games',
                       'Publicação bloqueada: nenhum jogo vinculado tem reconhecimento aprovado neste console. '
                       'Reconheça ao menos um jogo e solicite a aprovação da equipe.')
