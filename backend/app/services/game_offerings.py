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
    return f"""((exists (select 1 from console_connection_configs recognition_cfg
                       where recognition_cfg.console_id={console} and recognition_cfg.method='simulated')
                or exists (select 1 from game_launch_scripts recognition
                           where recognition.console_id={console} and recognition.game_id={game}
                             and recognition.title_id is not null
                             and recognition.detection_approved_at is not null))
                and {inventory_sql(console, game)})"""


def inventory_sql(console, game) -> str:
    """PS5/PSN: último inventário do contexto atual; LAN e feature desligada preservados."""
    return f"""(not exists (select 1 from global_settings
                            where key='psapp_link_enabled' and value='true'::jsonb)
        or not exists (select 1 from consoles ic join platforms ip on ip.id=ic.platform_id
                       join console_connection_configs cfg on cfg.console_id=ic.id
                       where ic.id={console} and ip.code='PS5' and cfg.network_route='internet_psn')
        or exists (
            select 1 from consoles ic
            join console_connection_configs cfg on cfg.console_id=ic.id
            join ps5_console_selections sel on sel.id=coalesce(ic.owner_ps5_selection_id,cfg.ps5_selection_id)
            join psapp_links link on link.psn_account_id=sel.psn_account_id
            join psn_accounts account on account.id=sel.psn_account_id
            join game_launch_scripts script on script.console_id=ic.id and script.game_id={game}
            join psapp_inventory_snapshots snap on snap.id=(
                select latest.id from psapp_inventory_snapshots latest
                where latest.console_id=ic.id and latest.psn_account_id=sel.psn_account_id
                  and latest.selection_id=sel.id and latest.selection_revision=sel.revision
                  and latest.link_revision=link.revision
                order by latest.captured_at desc, latest.id desc limit 1)
            where ic.id={console} and sel.invalidated_at is null
              and sel.console_id=ic.id and sel.physical_device_id=ic.physical_device_id
              and sel.owner_user_id is not distinct from ic.owner_user_id
              and account.status='linked' and account.agent_action is null
              and account.account_id=link.confirmed_account_id
              and link.state='active' and not link.cleanup_pending
              and snap.result='success' and snap.captured_at<=clock_timestamp()
              and snap.captured_at>clock_timestamp()-interval '5 minutes'
              and script.title_id=any(snap.codes)))"""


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
        raise conflict('no_recognized_games', publication_blocker(conn, console_id))


def publication_blocker(conn, console_id) -> str:
    """Explica a recusa: o que falta em cada jogo vinculado a ESTE console. Não decide quem publica."""
    rows = conn.execute(f'''select g.id game_id, g.title, g.status game_status, a.status link_status,
               a.ends_at>%s in_period,
               exists (select 1 from game_launch_scripts r where r.console_id=a.console_id and r.game_id=a.game_id
                       and r.title_id is not null and r.detection_approved_at is not null) approved,
               {inventory_sql('a.console_id', 'a.game_id')} in_inventory
        from console_game_assignments a join games g on g.id=a.game_id
        where a.console_id=%s and g.deleted_at is null order by g.title, g.id''',
                        (timeutil.now(), console_id)).fetchall()
    if not rows:
        return ('Publicação bloqueada: nenhum jogo vinculado a este console. '
                'Vincule um jogo publicado em "Vínculo de jogos".')
    games = {}
    for row in rows:
        game = games.setdefault(str(row['game_id']), {**row, 'links': set()})
        if row['in_period']:
            game['links'].add(row['link_status'])
    steps = {
        'link': 'vínculo cancelado ou vencido, vincule novamente em "Vínculo de jogos"',
        'period': 'período aguardando aprovação, a equipe precisa aprovar o vínculo',
        'draft': 'jogo em rascunho, publique no Catálogo',
        'catalog': 'jogo fora do ar, publique novamente no Catálogo',
        'detect': 'sem reconhecimento aprovado, detecte em "Detectar jogo no console" e peça a aprovação',
        'inventory': 'não confirmado na lista recente de jogos instalados, atualize os jogos instalados e tente de novo',
    }
    missing = {key: [] for key in steps}
    for game in games.values():
        found = []
        if 'active' not in game['links']:
            found.append('period' if 'pending_review' in game['links'] else 'link')
        if game['game_status'] != 'published':
            found.append('draft' if game['game_status'] == 'draft' else 'catalog')
        if not game['approved']:
            found.append('detect')
        elif not game['in_inventory']:
            found.append('inventory')
        for key in found:
            missing[key].append(game['title'])
    lines = [f"{steps[key]}: {', '.join(titles[:3])}{f' e mais {len(titles) - 3}' if len(titles) > 3 else ''}"
             for key, titles in missing.items() if titles]
    return ('Publicação bloqueada: nenhum jogo está pronto para o cliente neste console. '
            f"Para resolver: {'; '.join(lines)}.")
