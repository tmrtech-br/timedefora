"""MEL-0074 P4: inventário privado, fechado em falhas e vinculado à revisão."""
import logging
import re
from datetime import timedelta

from ..core import security
from ..core.db import after_commit, all_, audit_event, one, tx
from ..core.errors import AppError, conflict, not_found
from . import ps_app_link as authorization, psapp_flow as flow
from .settings_store import get_settings

TTL = 300
COOLDOWN = 30
log = logging.getLogger(__name__)


def normalize_code(value):
    if not isinstance(value, str):
        return ''
    match = re.fullmatch(r'((?:PPSA|CUSA|PCJS|PLJS|PLAS|PCAS|ELJM|ELAS)[0-9]{5})(?:_[0-9]{2})?', value.strip().upper())
    return match.group(1) if match else ''


def validate_result(value):
    invalid = {'result': 'invalid', 'codes': []}
    if not isinstance(value, dict) or value.get('result') not in ('success', 'unavailable', 'invalid'):
        return invalid
    codes = value.get('codes')
    if (not isinstance(codes, list) or len(codes) > 10000
            or any(not normalize_code(code) for code in codes)
            or (value['result'] != 'success' and codes)):
        return invalid
    return {'result': value['result'], 'codes': sorted({normalize_code(code) for code in codes})}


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
            if row.get('status', 'published') == 'published':
                games[str(row['id'])] = {'id': row['id'], 'title': row['title']}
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
    return row


def _latest(conn, context):
    return one(conn, '''select *, captured_at<=clock_timestamp()
        and captured_at>clock_timestamp()-interval '5 minutes' fresh
        from psapp_inventory_snapshots where psn_account_id=%s and console_id=%s
        and selection_id=%s and selection_revision=%s and link_revision=%s
        order by captured_at desc, id desc limit 1''',
        (context['psn_account_id'], context['console_id'], context['selection_id'],
         context['selection_revision'], context['link_revision']))


def _catalog(conn, console_id):
    return all_(conn, '''select distinct g.id, g.title, g.status, s.title_id
        from game_launch_scripts s join games g on g.id=s.game_id
        join game_platforms gp on gp.game_id=g.id
        join consoles c on c.id=%s and c.platform_id=gp.platform_id
        where g.deleted_at is null and s.title_id is not null
        and s.detection_approved_at is not null''', (console_id,))


def _view(conn, context, snapshot):
    games, pending = (match_catalog(snapshot['codes'], _catalog(conn, context['console_id']))
                      if snapshot['result'] == 'success' else ([], []))
    return {'result': snapshot['result'], 'captured_at': snapshot['captured_at'],
            'expires_at': snapshot['captured_at'] + timedelta(
                seconds=TTL if snapshot['result'] == 'success' else COOLDOWN),
            'refresh_after': snapshot['captured_at'] + timedelta(seconds=COOLDOWN),
            'games': games, 'pending': pending}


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
        duid = security.decrypt(context['device_identity_enc'])
        result = flow._send(target, 'inventory', {'duid': duid, 'vault_ref': str(context['vault_ref'])})
    except Exception:
        result = {'result': 'unavailable', 'codes': []}
    result = validate_result(result)
    fresh = _context(conn, account_id, console_id, owner_id=owner_id, lock=True)
    same_context(context, fresh)
    if target is not None and flow._transport(conn, account_id) != target:
        raise conflict('psapp_inventory_changed', 'O agente mudou. Consulte os jogos novamente.')
    snapshot = one(conn, '''insert into psapp_inventory_snapshots
        (psn_account_id,console_id,selection_id,selection_revision,link_revision,result,codes)
        values (%s,%s,%s,%s,%s,%s,%s) returning *''',
        (account_id, console_id, context['selection_id'], context['selection_revision'],
         context['link_revision'], result['result'], result['codes']))
    audit_event(conn, 'psn.inventory.' + result['result'], 'psn_accounts', account_id)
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


def require_game(conn, console_id, game_id, *, allow_pending=False, for_play=False):
    """No salvamento: sem rede sob a trava do console; cache vencido exige nova consulta."""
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
    if not latest or latest['result'] != 'success' or not latest['fresh']:
        raise conflict('psapp_inventory_expired', 'Atualize os jogos instalados antes de salvar.')
    if not latest['codes']:
        raise conflict('psapp_game_not_installed',
                       'Nenhum jogo instalado foi encontrado no PS5 selecionado desta conta. Atualize os jogos instalados.')
    rows = _catalog(conn, console_id)
    games, _ = match_catalog(latest['codes'], rows)
    if str(game_id) not in {str(game['id']) for game in games}:
        mapped = [row for row in rows if str(row['id']) == str(game_id)]
        if not mapped:
            if allow_pending and selected.get('network_route') == 'internet_psn' and latest['codes']:
                return  # Vínculo administrativo; a oferta continua exigindo detecção local aprovada.
            raise conflict('psapp_game_unmapped',
                           'Código do jogo ainda não mapeado. Vincule o jogo e faça a detecção neste PS5.')
        if not any(normalize_code(row['title_id']) in latest['codes'] for row in mapped):
            raise conflict('psapp_game_not_installed', 'Jogo não instalado no PS5 selecionado desta conta. Atualize os jogos instalados.')
        raise conflict('psapp_game_unmapped', 'Código do jogo ambíguo no catálogo. A equipe precisa corrigir o mapeamento.')
    if not allow_pending and not one(conn, '''select 1 from game_launch_scripts
        where console_id=%s and game_id=%s and title_id is not null
        and detection_approved_at is not null and title_id=any(%s) for share''',
        (console_id, game_id, latest['codes'])):
        raise conflict('psapp_detection_pending',
                       'Detecção pendente neste PS5. Detecte o jogo e aprove antes de liberar ao jogador.')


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
