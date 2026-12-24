"""MEL-0074 P4: inventário privado, fechado em falhas e vinculado à revisão."""
import logging
import re
import threading
import time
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
    de outros consoles ativos da plataforma: só jogo publicado com detecção aprovada.
    De consoles excluídos: só o jogo cadastrado pelo próprio dono deste console, e apenas para código sem outro
    mapeamento (card 511: recadastrar o console não pode fazer o jogo dele sumir). `detected` é deste console."""
    rows = all_(conn, '''select g.id, g.title, g.status, s.title_id,
        bool_or(s.console_id=c.id and s.detection_approved_at is not null) detected, false history
        from game_launch_scripts s
        join consoles src on src.id=s.console_id and src.deleted_at is null
        join games g on g.id=s.game_id
        join game_platforms gp on gp.game_id=g.id
        join consoles c on c.id=%s and c.platform_id=gp.platform_id
        where g.deleted_at is null and s.title_id is not null
        and (s.console_id=c.id or (s.detection_approved_at is not null and g.status='published'))
        group by g.id, g.title, g.status, s.title_id
        union all
        select distinct g.id, g.title, g.status, s.title_id, false detected, true history
        from game_launch_scripts s
        join consoles old on old.id=s.console_id and old.deleted_at is not null
        join games g on g.id=s.game_id
        join game_platforms gp on gp.game_id=g.id
        join consoles c on c.id=%s and c.platform_id=gp.platform_id
        where g.deleted_at is null and s.title_id is not null
        and old.owner_user_id=c.owner_user_id and g.created_by=c.owner_user_id''', (console_id, console_id))
    mapped = {normalize_code(row['title_id']) for row in rows if not row['history']}
    return [row for row in rows if not row['history'] or normalize_code(row['title_id']) not in mapped]


def known_code(conn, console_id, game_id) -> str:
    """Pista para o "Reconhecer jogo" quando o console ainda não tem o código: código de um reconhecimento aprovado
    deste jogo (cadastro excluído do próprio dono, com o filtro `history` de `_catalog`, ou jogo publicado em outro
    console ativo), só se consta no inventário atual deste PS5. Não copia roteiro nem aprovação (card 520)."""
    if get_settings(conn).get('psapp_link_enabled') is not True:
        return ''
    selected = _console_context(conn, console_id)
    if not selected or not selected['psn_account_id']:
        return ''
    try:
        context = _context(conn, selected['psn_account_id'], console_id)
    except AppError:   # vínculo incompleto: segue pela tela, como antes
        return ''
    latest = _latest_success(conn, context)
    if not latest:
        return ''
    rows = all_(conn, '''select s.title_id from game_launch_scripts s
        join consoles src on src.id=s.console_id
        join games g on g.id=s.game_id
        join game_platforms gp on gp.game_id=g.id
        join consoles c on c.id=%s and c.platform_id=gp.platform_id
        where g.id=%s and g.deleted_at is null and src.id<>c.id
        and s.title_id is not null and s.detection_approved_at is not null
        and case when src.deleted_at is null then g.status='published'
            else src.owner_user_id=c.owner_user_id and g.created_by=c.owner_user_id end
        order by (src.deleted_at is null), s.detection_approved_at desc''', (console_id, game_id))
    # Código que neste console já identifica outro jogo não serve de pista.
    taken = {normalize_code(row['title_id']) for row in _catalog(conn, console_id) if str(row['id']) != str(game_id)}
    usable = set(latest['codes']) - taken
    return next((code for row in rows if (code := normalize_code(row['title_id'])) in usable), '')


def name_unknown(conn, pending):
    """A Sony entrega só o código no inventário. O nome sai do que já foi reconhecido num console ativo com esse
    código, e só depois de aprovado pela equipe (o texto enviado pelo cliente não é prova; consoles excluídos são
    ignorados); sem isso fica só o código — nunca se deduz."""
    codes = [item['code'] for item in pending if item['reason'] == 'unknown']
    if not codes:
        return pending
    rows = all_(conn, '''select s.title_id, s.title_name from game_launch_scripts s
        join consoles src on src.id=s.console_id and src.deleted_at is null
        where s.title_id = any(%s) and s.detected_by is not null and s.detection_approved_at is not null and s.title_name<>''
        order by s.updated_at''', (codes,))
    names = {row['title_id']: row['title_name'] for row in rows}   # o mais recente prevalece
    return [{**item, 'name': names[item['code']]} if item['code'] in names else item for item in pending]


ENRICH_MAX_LOOKUPS = 3
ENRICH_TIME_BUDGET_SECONDS = 5.0


def _apply_resolved(item, resolved, validate_cover):
    if not isinstance(resolved, dict):
        return item
    needs_name = not item.get('name')
    needs_cover = not item.get('cover_url')
    updated = dict(item)
    if needs_name and isinstance(resolved.get('name'), str) and resolved['name'].strip():
        updated['name'] = resolved['name'].strip()[:120]
    cover = validate_cover(resolved.get('cover_url'))
    if needs_cover and cover:
        updated['cover_url'] = cover
    return updated


def enrich_pending_external(
    pending,
    *,
    resolver=None,
    cache_only=False,
    max_lookups=3,
    time_budget_seconds=5.0,
    clock=None,
):
    """Enriquece itens 'unknown' fora da transação do banco com nome e capa via catálogo externo (Sony Store / IGDB).

    - Acertos de cache em memória são sempre aproveitados sem gastar orçamento.
    - Com `cache_only=True`, nunca faz chamadas externas.
    - Com rede habilitada, limita tanto o número de consultas externas não cacheadas
      (`max_lookups`) quanto o orçamento total de tempo (`time_budget_seconds`); o restante permanece
      apenas com o código e é resolvido incrementalmente nas próximas chamadas.
    - Preserva sempre o nome já aprovado em console (`name_unknown`); nunca falha a listagem.
    """
    from . import title_catalog
    now_fn = clock or time.monotonic
    use_default_cache = resolver is None
    if resolver is None and not cache_only:
        if not title_catalog.code_lookup_enabled():
            cache_only = True
        else:
            resolver = title_catalog.resolve_title_by_code

    deadline = now_fn() + max(0.0, float(time_budget_seconds))
    out = []
    lookups = 0
    for item in pending:
        if item.get('reason') != 'unknown':
            out.append(item)
            continue
        needs_name = not item.get('name')
        needs_cover = not item.get('cover_url')
        if not (needs_name or needs_cover):
            out.append(item)
            continue
        if use_default_cache:
            hit, cached = title_catalog.get_cached_title_by_code(item['code'], clock=now_fn)
            if hit:
                out.append(_apply_resolved(item, cached, title_catalog.validate_store_image_url))
                continue
        if cache_only or resolver is None:
            out.append(item)
            continue
        remaining = deadline - now_fn()
        if lookups >= max_lookups or remaining <= 0:
            out.append(item)
            continue
        lookups += 1
        try:
            if resolver is title_catalog.resolve_title_by_code:
                resolved = resolver(item['code'], clock=now_fn, timeout=remaining)
            else:
                resolved = resolver(item['code'])
        except Exception:
            resolved = None
        out.append(_apply_resolved(item, resolved, title_catalog.validate_store_image_url))
    return out


def enrich_unknown(
    conn,
    pending,
    *,
    resolver=None,
    cache_only=False,
    max_lookups=3,
    time_budget_seconds=5.0,
    clock=None,
):
    """Combina reconhecimento aprovado local (`name_unknown`) com enriquecimento externo (`enrich_pending_external`)."""
    return enrich_pending_external(
        name_unknown(conn, pending),
        resolver=resolver,
        cache_only=cache_only,
        max_lookups=max_lookups,
        time_budget_seconds=time_budget_seconds,
        clock=clock,
    )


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
    if result.get('pending'):
        from . import title_catalog
        # Nenhuma espera de rede na listagem. A UI relê enquanto houver tarefas pendentes.
        result['pending'] = enrich_pending_external(result['pending'], cache_only=True)
        scheduled = 0
        for item in result['pending']:
            if (scheduled >= 4 or item.get('reason') != 'unknown'
                    or item.get('name') and item.get('cover_url')):
                continue
            if title_catalog.get_cached_title_by_code(item['code'])[0]:
                continue
            if title_catalog.code_lookup_enabled():
                title_catalog.schedule_title_code_lookup(item['code'])
                scheduled += 1
        if scheduled:
            result['metadata_pending'] = True
        # Uma tarefa de outro request pode ter concluído entre a leitura e o agendamento.
        result['pending'] = enrich_pending_external(result['pending'], cache_only=True)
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
    from ..core.db_egress import observed

    @observed('worker.psapp_inventory')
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


_VALID_SLUG_RE = re.compile(r'^[a-z0-9]+(?:-[a-z0-9]+)*$')
_VALID_AGE_RATINGS = frozenset({'L', '10', '12', '14', '16', '18'})


def _valid_http_url(url: str | None) -> bool:
    if not isinstance(url, str):
        return False
    clean = url.strip()
    return bool(clean) and len(clean) <= 500 and clean.lower().startswith(('https://', 'http://'))


def register_installed_game(
    conn,
    p,
    console_id,
    code,
    *,
    game_id=None,
    title='',
    slug=None,
    short_description='',
    description='',
    cover_url=None,
    banner_url=None,
    trailer_url=None,
    trailer_licensed=False,
    age_rating=None,
    release_date=None,
    requirements='',
    min_minutes=10,
    max_minutes=120,
    featured_manual=False,
    featured_rank=None,
    image_rights_notes='',
    stream_rights_allowed=False,
    is_coming_soon=False,
    platform_codes=None,
    genres=None,
):
    """Cadastra um jogo instalado sem cadastro: cria o jogo completo (rascunho, ou usa `game_id`) e grava o código
    (title_id) no roteiro deste console, sem aprovação de detecção. Recusa cadastro quase vazio."""
    from . import title_catalog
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
    platform = one(conn, 'select c.platform_id, p.code platform_code from consoles c join platforms p on p.id=c.platform_id where c.id=%s', (console_id,))
    if game_id is None:
        title = (title or '').strip()
        short_desc = (short_description or '').strip()
        full_desc = (description or '').strip()
        clean_cover = (cover_url or '').strip() or None
        clean_banner = (banner_url or '').strip() or None
        clean_trailer = (trailer_url or '').strip() or None
        clean_req = (requirements or '').strip()
        clean_rights = (image_rights_notes or '').strip()
        clean_age = (age_rating or '').strip() or None
        clean_genres = [g.strip() for g in (genres or []) if isinstance(g, str) and g.strip()][:30]
        if not 2 <= len(title) <= 120:
            raise AppError(422, 'invalid_title', 'Informe o nome do jogo (2 a 120 caracteres).')
        missing_fields: dict[str, str] = {}
        if len(short_desc) < 5:
            missing_fields['short_description'] = 'Informe uma frase de destaque (mínimo 5 caracteres).'
        if len(full_desc) < 10:
            missing_fields['description'] = 'Informe a descrição do jogo (mínimo 10 caracteres).'
        if not clean_cover or not _valid_http_url(clean_cover):
            missing_fields['cover_url'] = 'Informe uma URL HTTP/HTTPS válida para a capa do jogo.'
        if not clean_genres:
            missing_fields['genres'] = 'Informe pelo menos um gênero do jogo.'
        if missing_fields:
            raise AppError(
                422,
                'incomplete_game_registration',
                'Complete os dados obrigatórios do jogo antes de salvar (não é permitido salvar cadastro quase vazio).',
                {'fields': missing_fields},
            )
        if clean_banner and not _valid_http_url(clean_banner):
            raise AppError(422, 'invalid_media_url', 'Informe URL de banner HTTP ou HTTPS válida.')
        if clean_trailer and not _valid_http_url(clean_trailer):
            raise AppError(422, 'invalid_media_url', 'Informe URL de trailer HTTP ou HTTPS válida.')
        if clean_age and clean_age not in _VALID_AGE_RATINGS:
            raise AppError(422, 'validation_error', 'Classificação etária inválida.')
        if type(min_minutes) is not int or type(max_minutes) is not int or min_minutes < 10 or max_minutes < min_minutes:
            raise AppError(422, 'validation_error', 'A duração mínima é 10 minutos e a máxima deve ser igual ou maior que a mínima.')
        if slug is not None and str(slug).strip():
            clean_slug = str(slug).strip().lower()
            if len(clean_slug) > 100 or not _VALID_SLUG_RE.fullmatch(clean_slug):
                raise AppError(422, 'validation_error', 'Slug inválido (use letras minúsculas, números e hífen).')
            if one(conn, 'select 1 from games where slug=%s', (clean_slug,)):
                raise conflict('slug_taken', 'Já existe um jogo com este slug.')
        else:
            clean_slug = title_catalog.unique_game_slug(conn, title, fallback=code.lower())
            if one(conn, 'select 1 from games where slug=%s', (clean_slug,)):
                raise conflict('slug_taken', 'Já existe um jogo com este nome e código.')

        requested_platforms = [str(pc).strip().upper() for pc in (platform_codes or []) if str(pc).strip()]
        if platform['platform_code'] not in requested_platforms:
            requested_platforms.insert(0, platform['platform_code'])
        unique_platforms = list(dict.fromkeys(requested_platforms))
        plat_rows = all_(conn, 'select id, code from platforms where code = any(%s)', (unique_platforms,))
        if len(plat_rows) != len(unique_platforms):
            raise AppError(422, 'invalid_platform', 'Plataforma inválida.')

        from .catalog import invalidate_after_commit  # import tardio: evita ciclo
        invalidate_after_commit(conn)  # cadastro de jogo novo (rascunho) entra no catálogo só depois de publicado; mantém o cache coerente
        game = one(conn, '''insert into games(
                slug, title, short_description, description, cover_url, banner_url, trailer_url,
                trailer_licensed, age_rating, release_date, requirements, status,
                min_minutes, max_minutes, featured_manual, featured_rank,
                image_rights_notes, stream_rights_allowed, is_coming_soon, created_by, updated_by)
            values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'draft',%s,%s,%s,%s,%s,%s,%s,%s,%s)
            returning id, slug, title, status, cover_url''',
            (
                clean_slug, title, short_desc[:300], full_desc[:5000], clean_cover, clean_banner, clean_trailer,
                bool(trailer_licensed), clean_age, release_date, clean_req[:500],
                min_minutes, max_minutes, bool(featured_manual), featured_rank,
                clean_rights[:500], bool(stream_rights_allowed), bool(is_coming_soon),
                p.user_id, p.user_id,
            ))
        for pr in plat_rows:
            conn.execute('insert into game_platforms(game_id, platform_id) values (%s,%s) on conflict do nothing', (game['id'], pr['id']))
        for genre_name in dict.fromkeys(clean_genres):
            g_slug = re.sub(r'[^a-z0-9]+', '-', genre_name.lower()).strip('-') or 'genero'
            g_row = one(conn, 'insert into genres(slug, name) values (%s,%s) on conflict (slug) do update set name=genres.name returning id',
                        (g_slug, genre_name))
            conn.execute('insert into game_genres(game_id, genre_id) values (%s,%s) on conflict do nothing', (game['id'], g_row['id']))
        game = {**game, 'platform_codes': unique_platforms, 'genres': list(dict.fromkeys(clean_genres))}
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
    from .catalog import invalidate_after_commit as _invalidate_catalog  # import tardio: evita ciclo
    _invalidate_catalog(conn)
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
