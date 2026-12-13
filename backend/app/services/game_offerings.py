"""Reconhecimento exigido apenas para novas ofertas, nunca para reservas existentes."""
from ..core import timeutil
from ..core.errors import conflict


def offer_cache_key(conn, game_id) -> tuple:
    return offer_cache_keys(conn, [game_id])[str(game_id)]


def offer_cache_keys(conn, game_ids) -> dict[str, tuple]:
    """Revalida vínculos no banco antes de reutilizar ofertas, inclusive entre processos.

    xmin muda a cada escrita confirmada: uma baixa lógica, exclusão antiga ou
    revinculação invalida o resultado sem depender de TTL ou memória de outro worker.
    O instante de expiração é filtrado mesmo quando nenhuma linha foi escrita.
    O mapa deve ser compartilhado apenas dentro do request atual, nunca entre requests.
    """
    keys = {str(gid): [] for gid in game_ids}
    if not keys:
        return {}
    rows = conn.execute('''select a.game_id, a.id, a.xmin::text assignment_version,
                                  c.xmin::text console_version, cfg.xmin::text config_version
        from console_game_assignments a join consoles c on c.id=a.console_id
        left join console_connection_configs cfg on cfg.console_id=c.id
        where a.game_id = any(%s::uuid[]) and a.status in ('active','pending_review')
          and a.ends_at>%s and c.deleted_at is null
        order by a.id''', (list(keys), timeutil.now())).fetchall()
    for r in rows:
        keys[str(r['game_id'])].append((str(r['id']), r['assignment_version'], r['console_version'], r['config_version']))
    return {gid: tuple(versions) for gid, versions in keys.items()}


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
