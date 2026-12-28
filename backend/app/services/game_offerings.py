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
    ids = [str(gid) for gid in game_ids]
    if not ids:
        return {}
    return offer_keys(ids, conn.execute(*offer_keys_query(ids)).fetchall())


def offer_keys_query(game_ids) -> tuple[str, tuple]:
    """Consulta da chave de ofertas; usada também no pipeline do detalhe do jogo."""
    return ('''select a.game_id, a.id, a.xmin::text assignment_version,
                      c.xmin::text console_version, cfg.xmin::text config_version
               from console_game_assignments a join consoles c on c.id=a.console_id
               left join console_connection_configs cfg on cfg.console_id=c.id
               where a.game_id = any(%s::uuid[]) and a.status in ('active','pending_review')
                 and a.ends_at>%s and c.deleted_at is null
               order by a.id''', ([str(gid) for gid in game_ids], timeutil.now()))


def offer_keys(game_ids, rows) -> dict[str, tuple]:
    keys = {str(gid): [] for gid in game_ids}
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


def account_identity_sql(value: str) -> str:
    """Equivalente SQL de normalize_account; entrada inválida vira NULL (fail closed).

    NUMERIC evita overflow para IDs unsigned de 64 bits. O regex base64 exige
    oito bytes e padding canônico antes de decode, que nunca recebe lixo.
    `value` é uma expressão interna, nunca entrada do usuário.
    """
    little_endian = ' + '.join(
        f"get_byte(decode({value}, 'base64'), {i})::numeric * {256**i}"
        for i in range(8))
    return f"""(select case when identity_value > 0 and identity_value < 18446744073709551616
                          then identity_value end
        from (select case
            when {value} ~ '^[0-9]{{1,20}}$' then {value}::numeric
            when {value} ~ '^[A-Za-z0-9+/]{{10}}[AEIMQUYcgkosw048]=$' then {little_endian}
            end identity_value) normalized_identity)"""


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
              and {account_identity_sql('account.account_id')}={account_identity_sql('link.confirmed_account_id')}
              and link.state='active' and not link.cleanup_pending
              and snap.result='success' and snap.captured_at<=clock_timestamp()
              and snap.captured_at>clock_timestamp()-interval '5 minutes'
              and script.title_id=any(snap.codes)))"""


def publication_games(conn, console_id, *, owner=False, explain=True) -> dict:
    rows = conn.execute(f'''select distinct g.id game_id, g.title, {recognized_sql()} offered
        from console_game_assignments a join games g on g.id=a.game_id
        where a.console_id=%s and a.status='active' and a.ends_at>%s
          and g.status='published' and g.deleted_at is null order by g.title, g.id''',
                        (console_id, timeutil.now())).fetchall()
    report = {'offered_count': sum(bool(r['offered']) for r in rows),
              'excluded_games': [{'game_id': str(r['game_id']), 'title': r['title']} for r in rows if not r['offered']]}
    # Mesmo conjunto da tela launch-scripts: inclui rascunhos e vínculos em análise.
    # O indicador informa reconhecimento; aprovação e inventário continuam exigidos na oferta.
    detection = conn.execute('''select g.id, s.title_id, s.detected_at from games g
        left join game_launch_scripts s on s.game_id=g.id and s.console_id=%s
        where g.deleted_at is null and exists (
            select 1 from console_game_assignments a where a.console_id=%s and a.game_id=g.id
              and a.status in ('active','pending_review') and a.ends_at>%s)''',
        (console_id, console_id, timeutil.now())).fetchall()
    report['detection'] = {'total_count': len(detection),
                           'recognized_count': sum(bool(r['title_id'] and r['detected_at']) for r in detection)}
    if explain and not report['offered_count']:
        console = conn.execute('''select c.owner_user_id, c.is_published, cfg.method from consoles c
            left join console_connection_configs cfg on cfg.console_id=c.id where c.id=%s''', (console_id,)).fetchone()
        # Console simulado da casa publica sem jogo reconhecido: não há bloqueio a explicar.
        # Publicado não mostra o motivo: não gasta as consultas.
        if console and not console['is_published'] and (console['method'] != 'simulated' or console['owner_user_id']):
            report['blocker'] = publication_blocker(conn, console_id, owner=owner)
    return report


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


def require_publishable(conn, console_id, *, owner=False) -> None:
    """Chamado com o console travado, na transação que grava a publicação.

    Não se aplica a pagamento, preparação ou início de reservas já criadas.
    """
    lock_recognition(conn, [console_id])
    cfg = conn.execute('select method from console_connection_configs where console_id=%s', (console_id,)).fetchone()
    if cfg and cfg['method'] == 'simulated':
        return
    if not publication_games(conn, console_id, explain=False)['offered_count']:
        raise conflict('no_recognized_games', publication_blocker(conn, console_id, owner=owner))


def psn_ready_sql(console) -> str:
    """Só para explicar a recusa: conta PSN e seleção do PS5 em ordem (ou console que não depende delas)."""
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
            where ic.id={console} and sel.invalidated_at is null
              and sel.console_id=ic.id and sel.physical_device_id=ic.physical_device_id
              and sel.owner_user_id is not distinct from ic.owner_user_id
              and account.status='linked' and account.agent_action is null
              and {account_identity_sql('account.account_id')}={account_identity_sql('link.confirmed_account_id')}
              and link.state='active' and not link.cleanup_pending))"""


def publication_blocker(conn, console_id, *, owner=False) -> str:
    """Explica a recusa: o que falta nos jogos vinculados a ESTE console. Não decide quem publica.

    `owner` troca os nomes das telas e o que depende da equipe.
    """
    cfg = conn.execute('select method from console_connection_configs where console_id=%s', (console_id,)).fetchone()
    simulated = bool(cfg) and cfg['method'] == 'simulated'
    rows = conn.execute(f'''select g.id game_id, g.title, g.status game_status, a.status link_status,
               a.ends_at>%s in_period,
               exists (select 1 from game_launch_scripts r where r.console_id=a.console_id and r.game_id=a.game_id
                       and r.title_id is not null and r.detection_approved_at is not null) approved,
               exists (select 1 from game_launch_scripts r where r.console_id=a.console_id and r.game_id=a.game_id
                       and r.title_id is not null and r.detection_submitted_at is not null) submitted,
               {inventory_sql('a.console_id', 'a.game_id')} in_inventory
        from console_game_assignments a join games g on g.id=a.game_id
        where a.console_id=%s and g.deleted_at is null order by g.title, g.id''',
                        (timeutil.now(), console_id)).fetchall()
    link_screen = '"Jogos vinculados"' if owner else '"Vínculo de jogos"'
    if not rows:
        return ('Publicação bloqueada: nenhum jogo vinculado a este console. '
                f'Vincule um jogo publicado em {link_screen}.')
    psn = conn.execute(f"select {psn_ready_sql('c.id')} ready from consoles c where c.id=%s", (console_id,)).fetchone()
    psn_ready = simulated or bool(psn and psn['ready'])
    psn_reason = 'psn'
    if not psn_ready:
        identity = conn.execute(f'''select link.state, link.cleanup_pending,
                {account_identity_sql('account.account_id')} account_identity,
                {account_identity_sql('link.confirmed_account_id')} confirmed_identity
            from consoles c
            join console_connection_configs cfg on cfg.console_id=c.id
            join ps5_console_selections sel on sel.id=coalesce(c.owner_ps5_selection_id,cfg.ps5_selection_id)
            join psn_accounts account on account.id=sel.psn_account_id
            left join psapp_links link on link.psn_account_id=account.id
            where c.id=%s''', (console_id,)).fetchone()
        if not identity or identity['state'] != 'active' or identity['cleanup_pending']:
            psn_reason = 'psn_missing'
        elif identity['account_identity'] is None or identity['confirmed_identity'] is None:
            psn_reason = 'psn_invalid'
        elif identity['account_identity'] != identity['confirmed_identity']:
            psn_reason = 'psn_different'
    games = {}
    for row in rows:
        game = games.setdefault(str(row['game_id']), {**row, 'links': set()})
        if row['in_period'] and row['link_status'] in ('active', 'pending_review'):
            game['links'].add(row['link_status'])
    # Vínculos antigos (jogos retirados de propósito) só entram quando não há nenhum vigente.
    listed = [game for game in games.values() if game['links']] or list(games.values())
    steps = {
        'link': f'vínculo cancelado ou vencido, vincule novamente em {link_screen}',
        'period': ('período aguardando a aprovação da equipe' if owner
                   else 'período aguardando aprovação, a equipe precisa aprovar o vínculo'),
        'draft': ('jogo ainda em análise no catálogo, aguarde a equipe publicar' if owner
                  else 'jogo em rascunho, publique no Catálogo'),
        'catalog': ('jogo fora do ar no catálogo, fale com a equipe' if owner
                    else 'jogo fora do ar, publique novamente no Catálogo'),
        'detect': ('sem reconhecimento aprovado, reconheça em "Detectar jogo" e envie para a equipe' if owner
                   else 'sem reconhecimento aprovado, detecte em "Detectar jogo no console" e aprove'),
        'waiting': ('reconhecimento enviado, aguarde a aprovação da equipe' if owner
                    else 'reconhecimento enviado, a equipe precisa aprovar em "Detectar jogo no console"'),
        'psn': 'confira o vínculo da conta PSN e a seleção do PS5 em "Conexão e transmissão"',
        'psn_missing': 'vínculo do PlayStation App ausente ou cancelado, refaça o vínculo e selecione o PS5 em "Conexão e transmissão"',
        'psn_invalid': 'identidade da conta PSN inválida, refaça o vínculo PSN e do PlayStation App em "Conexão e transmissão"',
        'psn_different': 'conta PSN diferente da do PlayStation App, vincule a mesma conta e selecione o PS5 em "Conexão e transmissão"',
        'inventory': 'não confirmado na lista recente de jogos instalados, atualize os jogos instalados e tente de novo',
    }
    missing = {key: [] for key in steps}
    for game in listed:
        found = []
        if 'active' not in game['links']:
            found.append('period' if 'pending_review' in game['links'] else 'link')
        if game['game_status'] != 'published':
            found.append('draft' if game['game_status'] == 'draft' else 'catalog')
        if not simulated:
            if not game['approved']:
                found.append('waiting' if game['submitted'] else 'detect')
            if not psn_ready:
                found.append(psn_reason)
            elif game['approved'] and not game['in_inventory']:
                found.append('inventory')
        for key in found:
            missing[key].append(game['title'])
    lines = [f"{steps[key]}: {', '.join(titles[:3])}{f' e mais {len(titles) - 3}' if len(titles) > 3 else ''}"
             for key, titles in missing.items() if titles]
    return ('Publicação bloqueada: nenhum jogo está pronto para o cliente neste console. '
            f"Para liberar pelo menos um jogo: {'; '.join(lines)}.")
