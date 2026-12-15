"""MEL-0074 P4: inventário privado, fechado em falhas e vinculado à revisão."""
import logging
import re
import threading
from datetime import timedelta

from ..core import security
from ..core.db import after_commit, all_, audit_event, one, tx
from ..core.errors import AppError, conflict, not_found
from . import ps_app_link as authorization, psapp_flow as flow
from .settings_store import get_settings

TTL = 300
COOLDOWN = 30
RENEW_AFTER = 180   # margem de 2 minutos antes do TTL; também backoff periódico de falha
PERIODIC_BATCH = 12
STALE_MAX_AGE = '24 hours'   # teto do último sucesso aceito no preparo de reserva já paga
_renewing = set()
_renewing_lock = threading.Lock()
_renew_slots = threading.BoundedSemaphore(3)   # teto global de renovações em segundo plano por processo
log = logging.getLogger(__name__)


def normalize_code(value):
    if not isinstance(value, str):
        return ''
    match = re.fullmatch(r'((?:PPSA|CUSA|PCJS|PLJS|PLAS|PCAS|ELJM|ELAS)[0-9]{5})(?:_[0-9]{2})?', value.strip().upper())
    return match.group(1) if match else ''


def safe_reason(value):
    return value if isinstance(value, str) and value in (
        'sony_unavailable', 'link_expired', 'agent_unavailable', 'cooldown', 'link_changed') else None


def validate_result(value):
    invalid = {'result': 'invalid', 'codes': []}
    if not isinstance(value, dict) or value.get('result') not in ('success', 'unavailable', 'invalid'):
        return invalid
    codes = value.get('codes')
    if (not isinstance(codes, list) or len(codes) > 10000
            or any(not normalize_code(code) for code in codes)
            or (value['result'] != 'success' and codes)):
        return invalid
    result = {'result': value['result'], 'codes': sorted({normalize_code(code) for code in codes})}
    if value['result'] == 'unavailable' and safe_reason(value.get('reason')):
        result['reason'] = value['reason']
    return result


def match_catalog(codes, rows):
    # Cada title ID identifica explicitamente região/edição. Nunca comparar nomes,
    # remover dígitos ou extrapolar para outros códigos da mesma franquia.
    mapping = {}
    for row in rows:
        code = normalize_code(row['title_id'])
        if code:
            mapping.setdefault(code, {})[str(row['id'])] = row
    games, pending = {}, []
    for code in sorted(set(codes)):
        matches = mapping.get(code, {})
        if len(matches) != 1:
            pending.append({'code': code, 'reason': 'ambiguous' if matches else 'unknown'})
        else:
            row = next(iter(matches.values()))
            # Rascunho (jogo recém-cadastrado) é vinculável; só a venda exige publicação.
            if row.get('status', 'published') in ('published', 'draft'):
                games[str(row['id'])] = {'id': row['id'], 'title': row['title'],
                                         'status': row.get('status', 'published'),
                                         'detected': bool(row.get('detected', True))}
            else:
                pending.append({'code': code, 'reason': 'unpublished'})
    return sorted(games.values(), key=lambda g: (g['title'], str(g['id']))), pending


def reusable(snapshot, now):
    if not snapshot:
        return False
    age = (now - snapshot['captured_at']).total_seconds()
    return 0 <= age < (TTL if snapshot['result'] == 'success' else COOLDOWN)


def same_context(before, after):
    keys = ('selection_id', 'selection_revision', 'link_revision', 'vault_ref', 'agent_id')
    if not after or any(before[key] != after[key] for key in keys):
        raise conflict('psapp_inventory_changed', 'O vínculo ou a seleção mudou. Consulte os jogos novamente.')


def failure_kind(error):
    """Tipo seguro da falha para log: classe da exceção ou status HTTP; nunca mensagem, token, duid ou corpo."""
    status = getattr(error, 'status_code', None) or getattr(error, 'status', None)
    return type(error).__name__ + (':' + str(status) if isinstance(status, int) else '')


def _authorize(conn, p, account_id, owner_scope):
    flow.require_enabled(conn)
    authorization._context(conn, p, account_id, owner_scope, 'link', authorization.VERSION)
    flow._scope_consoles(conn, p, account_id, owner_scope)


def _context(conn, account_id, console_id, *, owner_id=None, lock=False):
    row = one(conn, '''select s.id selection_id, s.revision selection_revision,
        l.revision link_revision, l.vault_ref, a.agent_id, s.device_identity_enc,
        s.psn_account_id, s.console_id
        from ps5_console_selections s join psapp_links l on l.psn_account_id=s.psn_account_id
        join psn_accounts a on a.id=s.psn_account_id join consoles c on c.id=s.console_id
        join platforms p on p.id=c.platform_id
        where s.psn_account_id=%s and s.console_id=%s and s.invalidated_at is null
        and c.deleted_at is null and p.code='PS5' and l.state='active' and not l.cleanup_pending
        and a.status='linked' and a.agent_action is null
        and s.owner_user_id is not distinct from c.owner_user_id
        and s.physical_device_id=c.physical_device_id
        and (s.id=c.owner_ps5_selection_id or exists(select 1 from console_connection_configs cfg
            where cfg.console_id=c.id and cfg.psn_account_id=a.id and cfg.ps5_selection_id=s.id))
        and (%s::uuid is null or (a.owner_user_id=%s and c.owner_user_id=%s))
        ''' + ('for share of a,l,s' if lock else ''),
        (account_id, console_id, owner_id, owner_id, owner_id))
    if not row or not flow._current_identity(conn, account_id):
        raise conflict('psapp_inventory_incomplete', 'Conclua o vínculo e selecione o PS5 para consultar os jogos.')
    cloud_duid_enc = _cloud_duid_for_inventory(conn, console_id, account_id, row['vault_ref'])
    if cloud_duid_enc:
        row = {**row, 'cloud_duid_enc': cloud_duid_enc}
    return row


def _cloud_duid_for_inventory(conn, console_id, account_id, vault_ref):
    """D6: prioriza o DUID Cloud confirmado em ps5_cloud_bindings sobre a seleção Remote Play."""
    from . import ps5_cloud
    if not ps5_cloud._table_exists(conn):
        return None
    binding = one(conn, '''select b.cloud_duid_enc
        from consoles c
        left join console_connection_configs cfg on cfg.console_id=c.id
        join ps5_cloud_bindings b on b.id=coalesce(cfg.ps5_cloud_binding_id, c.owner_ps5_cloud_binding_id)
        where c.id=%s and b.console_id=c.id and b.psn_account_id=%s
          and b.psapp_vault_ref=%s and b.invalidated_at is null''',
        (console_id, account_id, vault_ref))
    return binding['cloud_duid_enc'] if binding else None


def _latest(conn, context):
    return one(conn, '''select *, captured_at<=clock_timestamp()
        and captured_at>clock_timestamp()-interval '5 minutes' fresh
        from psapp_inventory_snapshots where psn_account_id=%s and console_id=%s
        and selection_id=%s and selection_revision=%s and link_revision=%s
        order by captured_at desc, id desc limit 1''',
        (context['psn_account_id'], context['console_id'], context['selection_id'],
         context['selection_revision'], context['link_revision']))


def _catalog(conn, console_id):
    """Código -> jogo. Deste console: qualquer roteiro com código (detecção pode estar pendente);
    de outros consoles da plataforma: só jogo publicado com detecção aprovada. `detected` é deste console."""
    return all_(conn, '''select g.id, g.title, g.status, s.title_id,
        bool_or(s.console_id=c.id and s.detection_approved_at is not null) detected
        from game_launch_scripts s join games g on g.id=s.game_id
        join game_platforms gp on gp.game_id=g.id
        join consoles c on c.id=%s and c.platform_id=gp.platform_id
        where g.deleted_at is null and s.title_id is not null
        and (s.console_id=c.id or (s.detection_approved_at is not null and g.status='published'))
        group by g.id, g.title, g.status, s.title_id''', (console_id,))


def name_unknown(conn, pending):
    """A Sony entrega só o código no inventário. O nome sai do que já foi reconhecido num console com esse
    código, e só depois de aprovado pela equipe (o texto enviado pelo cliente não é prova);
    sem isso fica só o código — nunca se deduz."""
    codes = [item['code'] for item in pending if item['reason'] == 'unknown']
    if not codes:
        return pending
    rows = all_(conn, '''select title_id, title_name from game_launch_scripts
        where title_id = any(%s) and detected_by is not null and detection_approved_at is not null and title_name<>''
        order by updated_at''', (codes,))
    names = {row['title_id']: row['title_name'] for row in rows}   # o mais recente prevalece
    return [{**item, 'name': names[item['code']]} if item['code'] in names else item for item in pending]


def _view(conn, context, snapshot):
    games, pending = (match_catalog(snapshot['codes'], _catalog(conn, context['console_id']))
                      if snapshot['result'] == 'success' else ([], []))
    reason = None
    if snapshot['result'] == 'unavailable':
        # Usa a auditoria existente, sem migration ou armazenamento de mensagens externas.
        event = one(conn, '''select details->>'reason' reason from audit_logs
            where source='app' and action='psn.inventory.unavailable'
            and table_name='psn_accounts' and record_id=%s
            and details->>'snapshot_id'=%s order by occurred_at desc, id desc limit 1''',
            (str(context['psn_account_id']), str(snapshot['id'])))
        reason = safe_reason(event['reason']) if event else None
    return {'result': snapshot['result'], **({'reason': reason} if reason else {}),
            'captured_at': snapshot['captured_at'],
            'expires_at': snapshot['captured_at'] + timedelta(
                seconds=TTL if snapshot['result'] == 'success' else COOLDOWN),
            'refresh_after': snapshot['captured_at'] + timedelta(seconds=COOLDOWN),
            'games': games, 'pending': name_unknown(conn, pending)}


def _read(conn, account_id, console_id, *, refresh=False, owner_id=None):
    flow.require_enabled(conn)
    context = _context(conn, account_id, console_id, owner_id=owner_id)
    # Trava transacional PostgreSQL: funciona entre workers; não é mutex em memória.
    locked = one(conn, 'select pg_try_advisory_xact_lock(hashtextextended(%s,0)) acquired',
                 ('psapp-inventory:' + str(account_id) + ':' + str(console_id),))
    if not locked['acquired']:
        raise conflict('psapp_inventory_busy', 'Atualização em andamento. Aguarde.')
    latest = _latest(conn, context)
    now = one(conn, 'select clock_timestamp() instant')['instant']
    if latest and refresh and 0 <= (now-latest['captured_at']).total_seconds() < COOLDOWN:
        raise AppError(429, 'psapp_inventory_cooldown', 'Aguarde antes de atualizar os jogos novamente.')
    if not refresh and reusable(latest, now):
        return _view(conn, context, latest)
    target = None
    try:
        target = flow._transport(conn, account_id)
        enc = context.get('cloud_duid_enc')
        if not enc:
            log.warning('psapp_inventory_usando_selecao_legada console_id=%s', console_id)
            enc = context['device_identity_enc']
        duid = security.decrypt(enc)
        result = flow._send(target, 'inventory', {'duid': duid, 'vault_ref': str(context['vault_ref'])})
    except Exception as error:
        log.warning('psapp_inventory_falhou etapa=agente tipo=%s', failure_kind(error))
        result = {'result': 'unavailable', 'codes': [], 'reason': 'agent_unavailable'}
    result = validate_result(result)
    if result['result'] != 'success':
        log.warning('psapp_inventory_resultado resultado=%s motivo=%s',
                    result['result'], result.get('reason', 'unknown'))
    fresh = _context(conn, account_id, console_id, owner_id=owner_id, lock=True)
    same_context(context, fresh)
    if target is not None and flow._transport(conn, account_id) != target:
        raise conflict('psapp_inventory_changed', 'O agente mudou. Consulte os jogos novamente.')
    snapshot = one(conn, '''insert into psapp_inventory_snapshots
        (psn_account_id,console_id,selection_id,selection_revision,link_revision,result,codes)
        values (%s,%s,%s,%s,%s,%s,%s) returning *''',
        (account_id, console_id, context['selection_id'], context['selection_revision'],
         context['link_revision'], result['result'], result['codes']))
    audit_event(conn, 'psn.inventory.' + result['result'], 'psn_accounts', account_id,
                details={'snapshot_id': str(snapshot['id']), 'reason': result.get('reason')})
    return _view(conn, context, snapshot)


def games(p, account_id, console_id, *, refresh=False, owner_scope=False):
    with tx(p.user_id) as conn:
        _authorize(conn, p, account_id, owner_scope)
        if owner_scope and not one(conn, '''select 1 from consoles where id=%s
            and owner_user_id=%s and deleted_at is null''', (console_id, p.user_id)):
            raise not_found()
        result = _read(conn, account_id, console_id, refresh=refresh,
                       owner_id=p.user_id if owner_scope else None)
        _authorize(conn, p, account_id, owner_scope)
        return result


def _console_context(conn, console_id):
    return one(conn, '''select s.psn_account_id, cfg.network_route from consoles c join platforms p on p.id=c.platform_id
        left join console_connection_configs cfg on cfg.console_id=c.id
        left join ps5_console_selections s on s.id=coalesce(c.owner_ps5_selection_id,cfg.ps5_selection_id)
        and s.invalidated_at is null where c.id=%s and p.code='PS5' ''', (console_id,))


def _latest_success(conn, context):
    return one(conn, '''select * from psapp_inventory_snapshots where psn_account_id=%s and console_id=%s
        and selection_id=%s and selection_revision=%s and link_revision=%s and result='success'
        and captured_at<=clock_timestamp() and captured_at>clock_timestamp()-interval '24 hours'
        order by captured_at desc, id desc limit 1''',
        (context['psn_account_id'], context['console_id'], context['selection_id'],
         context['selection_revision'], context['link_revision']))


def require_game(conn, console_id, game_id, *, allow_pending=False, for_play=False, allow_stale=False):
    """Só aceita jogo cujo código consta no inventário do PS5 selecionado.

    Sem rede sob a trava do console: quem chama renova antes (`ensure_fresh`). `allow_stale` vale só para o
    preparo de reserva já paga: se a renovação falhou, usa o último inventário com sucesso do contexto atual
    (mesma conta, seleção e revisão do vínculo). Novas reservas e vínculos exigem a lista de até 5 min."""
    if get_settings(conn).get('psapp_link_enabled') is not True:
        return
    if for_play and not one(conn, '''select 1 from console_connection_configs cfg
        join consoles c on c.id=cfg.console_id join platforms p on p.id=c.platform_id
        where c.id=%s and p.code='PS5' and cfg.network_route='internet_psn' ''', (console_id,)):
        return
    selected = _console_context(conn, console_id)
    if selected is None:  # PS4 permanece no fluxo atual.
        return
    if not selected['psn_account_id']:
        raise conflict('psapp_inventory_incomplete', 'Vincule a conta e selecione o PS5.')
    context = _context(conn, selected['psn_account_id'], console_id, lock=True)
    latest = _latest(conn, context)
    if allow_stale and (not latest or latest['result'] != 'success' or not latest['fresh']):
        latest = _latest_success(conn, context) or latest
    if latest and latest['result'] != 'success':
        raise conflict('psapp_inventory_unavailable',
                       'A Sony não respondeu ao consultar os jogos instalados. Tente atualizar a lista em instantes.')
    if not latest or (not allow_stale and not latest['fresh']):
        raise conflict('psapp_inventory_expired',
                       'A lista de jogos expirou. Atualize a lista de jogos instalados e tente de novo.')
    if not latest['codes']:
        raise conflict('psapp_game_not_installed',
                       'Nenhum jogo instalado foi encontrado no PS5 selecionado desta conta. Atualize os jogos instalados.')
    if allow_stale and not latest.get('fresh'):
        log.info('psapp_inventory_usando_ultimo_sucesso')
    rows = _catalog(conn, console_id)
    games, _ = match_catalog(latest['codes'], rows)
    if str(game_id) not in {str(game['id']) for game in games}:
        mapped = [row for row in rows if str(row['id']) == str(game_id)]
        if not mapped:
            raise conflict('psapp_game_unmapped',
                           'Este jogo não tem código de PS5 cadastrado. Cadastre o código em "Jogos instalados sem cadastro".')
        if not any(normalize_code(row['title_id']) in latest['codes'] for row in mapped):
            raise conflict('psapp_game_not_installed', 'Jogo não instalado no PS5 selecionado desta conta. Atualize os jogos instalados.')
        raise conflict('psapp_game_unmapped', 'Código do jogo ambíguo no catálogo. A equipe precisa corrigir o mapeamento.')
    if not allow_pending and next(g for g in games if str(g['id']) == str(game_id))['status'] != 'published':
        raise conflict('psapp_game_unpublished', 'Jogo ainda não publicado: não pode ser liberado ao jogador.')
    if not allow_pending and not one(conn, '''select 1 from game_launch_scripts
        where console_id=%s and game_id=%s and title_id is not null
        and detection_approved_at is not null and title_id=any(%s) for share''',
        (console_id, game_id, latest['codes'])):
        raise conflict('psapp_detection_pending',
                       'Detecção pendente neste PS5. Detecte o jogo e aprove antes de liberar ao jogador.')


def ensure_fresh(console_id, *, only_psn=False, proactive=False):
    """Renova uma vez o inventário vencido (ou com 3 min no job), fora da trava do console. Respeita lock e cooldown
    (`_read`); nunca levanta: quem decide é `require_game`."""
    try:
        with tx() as conn:
            if get_settings(conn).get('psapp_link_enabled') is not True:
                return
            selected = _console_context(conn, console_id)
            if not selected or not selected['psn_account_id']:
                return
            if only_psn and selected.get('network_route') != 'internet_psn':
                return   # PS5 na LAN não consulta a Sony para jogar
            context = _context(conn, selected['psn_account_id'], console_id)
            latest = _latest(conn, context)
            refresh = False
            if latest and latest['result'] == 'success' and latest['fresh']:
                if not proactive:
                    return
                now = one(conn, 'select clock_timestamp() instant')['instant']
                if (now - latest['captured_at']).total_seconds() < RENEW_AFTER:
                    return
                refresh = True   # aos 3 min: não reutilizar o cache que ainda vale 5 min
            _read(conn, selected['psn_account_id'], console_id, refresh=refresh)
    except Exception as error:
        log.info('psapp_inventory_renovacao_ignorada tipo=%s', failure_kind(error))


def ensure_fresh_background(console_id, *, proactive=False):
    """Renovação fora do caminho crítico (join do jogador, laço do worker): thread própria, uma por console,
    sem espera. O preparo usa o último sucesso (allow_stale); a lista renovada vale para o próximo."""
    key = str(console_id)
    with _renewing_lock:
        if key in _renewing:
            return
        if not _renew_slots.acquire(blocking=False):
            return   # sem vaga: o próximo ciclo tenta de novo; não acumula threads nem conexões do pool
        _renewing.add(key)
    def work():
        try:
            ensure_fresh(console_id, only_psn=True, **({'proactive': True} if proactive else {}))
        finally:
            _renew_slots.release()
            with _renewing_lock:
                _renewing.discard(key)
    try:
        threading.Thread(target=work, name='psapp-inventory-renew', daemon=True).start()
        return True
    except Exception:
        _renew_slots.release()
        with _renewing_lock:
            _renewing.discard(key)


def refresh_due():
    """Etapa periódica do worker: enumera sem FOR UPDATE e despacha após fechar a transação.

    Os mais antigos vêm primeiro, em lotes limitados; threads/slots são compartilhados com join/preparo.
    Cada captura revalida contexto e usa advisory lock PostgreSQL/cooldown, inclusive entre workers.
    Falhas ficam no histórico e aguardam 3 min; nunca removemos o último sucesso do preparo pago.
    """
    from .game_offerings import account_identity_sql
    try:
        with tx() as conn:
            if get_settings(conn).get('psapp_link_enabled') is not True:
                return 0
            due = all_(conn, f'''select c.id console_id from consoles c
                join platforms p on p.id=c.platform_id
                join console_connection_configs cfg on cfg.console_id=c.id
                join ps5_console_selections s on s.id=coalesce(c.owner_ps5_selection_id,cfg.ps5_selection_id)
                join psn_accounts a on a.id=s.psn_account_id
                join psapp_links l on l.psn_account_id=a.id
                left join lateral (select captured_at from psapp_inventory_snapshots snap
                    where snap.console_id=c.id and snap.psn_account_id=a.id
                    and snap.selection_id=s.id and snap.selection_revision=s.revision
                    and snap.link_revision=l.revision
                    order by captured_at desc, id desc limit 1) latest on true
                where c.deleted_at is null and p.code='PS5' and cfg.network_route='internet_psn'
                and s.invalidated_at is null and s.console_id=c.id
                and s.physical_device_id=c.physical_device_id
                and s.owner_user_id is not distinct from c.owner_user_id
                and a.status='linked' and a.agent_action is null
                and l.state='active' and not l.cleanup_pending
                and {account_identity_sql('a.account_id')}={account_identity_sql('l.confirmed_account_id')}
                and (latest.captured_at is null or
                    latest.captured_at<=clock_timestamp()-%s::integer * interval '1 second')
                order by latest.captured_at asc nulls first, c.id limit %s''',
                (RENEW_AFTER, PERIODIC_BATCH))
        return sum(bool(ensure_fresh_background(row['console_id'], proactive=True)) for row in due)
    except Exception as error:
        log.warning('psapp_inventory_periodico_falhou tipo=%s', failure_kind(error))
        return 0


def register_installed_game(conn, p, console_id, code, *, game_id=None, title='', cover_url=None):
    """Cadastra um jogo instalado sem cadastro: cria o jogo (rascunho, ou usa `game_id`) e grava o código
    (title_id) no roteiro deste console, sem aprovação de detecção. Não há tabela nova."""
    code = normalize_code(code)
    if code:   # serializa cadastros do mesmo código no console (sem unique no banco)
        conn.execute('select pg_advisory_xact_lock(hashtextextended(%s,0))', ('psapp-code:' + str(console_id) + ':' + code,))
    selected = _console_context(conn, console_id) if code else None
    if not code or not selected or not selected['psn_account_id']:
        raise conflict('psapp_inventory_incomplete', 'Informe um código válido de PS5 com o console vinculado.')
    context = _context(conn, selected['psn_account_id'], console_id, lock=True)
    latest = _latest(conn, context)
    if not latest or latest['result'] != 'success' or not latest['fresh']:
        raise conflict('psapp_inventory_expired', 'A lista de jogos expirou. Atualize a lista antes de cadastrar.')
    if code not in latest['codes']:
        raise conflict('psapp_game_not_installed', 'Este código não está instalado no PS5 selecionado.')
    if any(normalize_code(row['title_id']) == code for row in _catalog(conn, console_id)):
        raise conflict('psapp_code_mapped', 'Este código já pertence a um jogo do catálogo.')
    platform = one(conn, 'select c.platform_id from consoles c where c.id=%s', (console_id,))
    if game_id is None:
        title = (title or '').strip()
        if not 2 <= len(title) <= 120:
            raise AppError(422, 'invalid_title', 'Informe o nome do jogo (2 a 120 caracteres).')
        if cover_url and (len(cover_url) > 500 or not cover_url.lower().startswith(('https://', 'http://'))):
            raise AppError(422, 'invalid_media_url', 'Informe URL de capa HTTP ou HTTPS.')
        slug = (re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')[:60] or 'jogo') + '-' + code.lower()
        if one(conn, 'select 1 from games where slug=%s', (slug,)):
            raise conflict('slug_taken', 'Já existe um jogo com este nome e código.')
        game = one(conn, '''insert into games(slug,title,cover_url,status,created_by,updated_by)
            values (%s,%s,%s,'draft',%s,%s) returning id,title,status''',
            (slug, title, cover_url or None, p.user_id, p.user_id))
        conn.execute('insert into game_platforms(game_id, platform_id) values (%s,%s)', (game['id'], platform['platform_id']))
    else:
        game = one(conn, '''select g.id,g.title,g.status from games g join game_platforms gp on gp.game_id=g.id
            where g.id=%s and g.deleted_at is null and gp.platform_id=%s''', (game_id, platform['platform_id']))
        if not game:
            raise not_found('Jogo inexistente nesta plataforma.')
        if one(conn, 'select 1 from game_launch_scripts where console_id=%s and game_id=%s and title_id is not null',
               (console_id, game_id)):
            raise conflict('psapp_code_mapped', 'Este jogo já tem outro código neste console. Corrija em Detectar jogo.')
    conn.execute('''insert into game_launch_scripts(console_id, game_id, title_id, title_name, updated_by, updated_at)
        values (%s,%s,%s,%s,%s,clock_timestamp()) on conflict (console_id, game_id) do update
        set title_id=excluded.title_id, title_name=excluded.title_name, detection_approved_at=null,
            detection_submitted_at=null, updated_by=excluded.updated_by, updated_at=excluded.updated_at''',
        (console_id, game['id'], code, game['title'], p.user_id))
    audit_event(conn, 'psn.inventory.game_registered', 'consoles', console_id,
                details={'game_id': str(game['id']), 'code': code})
    return game


def schedule_refresh(conn, account_id, console_id=None):
    if get_settings(conn).get('psapp_link_enabled') is not True:
        return
    def update():
        try:
            with tx() as current:
                consoles = ([{'console_id': console_id}] if console_id else all_(current,
                    '''select distinct console_id from ps5_console_selections
                    where psn_account_id=%s and invalidated_at is null''', (account_id,)))
            for row in consoles:
                try:
                    with tx() as current:
                        _read(current, account_id, row['console_id'])
                except Exception:
                    log.warning('psapp_inventory_refresh_failed')
        except Exception:
            # Vínculo/seleção já confirmados: uma falha no cache não desfaz o cadastro.
            log.warning('psapp_inventory_refresh_failed')
    after_commit(conn, update)
