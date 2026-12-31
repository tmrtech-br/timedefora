"""Roteiros de abertura dos jogos: menu "Roteiros" do proprietário (consoles dele) e da equipe (qualquer console)."""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ..core import timeutil
from ..core.db import all_, audit_event, one, tx
from ..core.deps import Principal, require_role
from ..core.errors import AppError, conflict, not_found
from ..gamebridge import AdapterError, get_adapter
from ..services import launch_scripts as ls
from ..services import owner_payouts
from ..services.console_profiles import lock_material_version, guard_material, guard_profile
from ..services.consoles import console_ref
from .common import jsonable
from .owner import enrolled_owner, require_connection_tested

owner_router = APIRouter(prefix='/owner/consoles/{console_id}', tags=['owner'])
admin_router = APIRouter(prefix='/admin/consoles/{console_id}', tags=['admin'])
OPERATOR = require_role('operator')


class ScriptIn(BaseModel):
    expected_profile_version: int | None = Field(default=None, ge=0)
    steps: list[str] = Field(default_factory=list, max_length=ls.MAX_STEPS)
    images: dict[str, dict] = Field(default_factory=dict)


class TitleIn(BaseModel):
    recognition_token: UUID | None = None
    expected_profile_version: int | None = Field(default=None, ge=0)
    from_detection: bool = False             # confirma o jogo achado pelo "Reconhecer": o print vem direto do agente
    title_id: str = Field(pattern=r'^[A-Za-z]{4}\d{5}(_\d{2})?$')
    title_name: str = Field(default='', max_length=120)
    settle_seconds: int | None = Field(default=None, ge=0, le=300)


class PinIn(BaseModel):
    pin: str = Field(pattern=r'^\d{8}$')     # PIN de 8 dígitos da tela "Adicionar dispositivo" do PS4


class StartIn(BaseModel):
    recognition_token: UUID | None = None
    start: Literal['auto', 'welcome', 'menu'] = 'auto'   # como o console está agora (o usuário informa ou o sistema lê)


class TestIn(BaseModel):
    expected_profile_version: int | None = Field(default=None, ge=0)
    start: Literal['auto', 'welcome', 'menu'] = 'auto'
    steps: list[str] | None = None            # roteiro ainda não salvo (rascunho na tela); senão o salvo
    images: dict[str, dict] | None = None


def _console(conn, console_id: UUID, owner_id: str | None):
    row = one(conn, '''select c.id, c.name, p.code platform_code from consoles c join platforms p on p.id=c.platform_id
                       where c.id=%s and c.deleted_at is null and (%s::uuid is null or c.owner_user_id=%s::uuid)''',
              (console_id, owner_id, owner_id))
    if not row:
        raise not_found()
    return row


def _linked_game(conn, console_id: UUID, game_id: UUID):
    game = one(conn, '''select g.id, g.slug, g.title from games g where g.id=%s and g.deleted_at is null
                        and (exists (select 1 from console_game_assignments a where a.console_id=%s and a.game_id=g.id
                                     and a.status in ('active','pending_review'))
                             or exists (select 1 from game_launch_scripts s where s.console_id=%s and s.game_id=g.id))''',
               (game_id, console_id, console_id))
    if not game:
        raise not_found('Jogo não vinculado a este console.')
    return game


def _list(console_id: UUID, owner_id: str | None):
    with tx() as conn:
        console = _console(conn, console_id, owner_id)
        rows = all_(conn, '''
            select g.id game_id, g.title, g.slug, g.status game_status, s.steps, s.images, s.updated_at, s.title_id, s.title_name, s.settle_seconds,
                   s.evidence_png, s.detected_at, s.detection_submitted_at, s.detection_approved_at, s.detection_notes
            from games g left join game_launch_scripts s on s.game_id=g.id and s.console_id=%s
            where g.deleted_at is null and exists (
                select 1 from console_game_assignments a where a.console_id=%s and a.game_id=g.id
                  and a.status in ('active','pending_review') and a.ends_at>%s)
            order by g.title''', (console_id, console_id, timeutil.now()))
        ref = console_ref(conn, console_id)
        account = one(conn, '''select pa.online_id from console_connection_configs cc join psn_accounts pa
                               on pa.id=coalesce(cc.psn_account_id, (select owner_requested_psn_account_id from consoles where id=%s))
                               where cc.console_id=%s''', (console_id, console_id))
    return jsonable({'console': console, 'psn_online_id': account['online_id'] if account else None, 'games': [{**r, 'steps': r['steps'] or [], 'images': r['images'] or {}} for r in rows],
                     'agent_ready': bool(ref.agent_endpoint and ref.method != 'unconfigured'),
                     'buttons': list(ls.BUTTONS)})


def _save(console_id: UUID, game_id: UUID, body: ScriptIn, p: Principal, owner_id: str | None):
    steps, images = ls.validate(body.steps, body.images)
    with tx(p.user_id) as conn:
        _console(conn, console_id, owner_id)
        profile_version = lock_material_version(conn, console_id, body.expected_profile_version)
        if owner_id is not None:
            require_connection_tested(conn, console_id)
        _linked_game(conn, console_id, game_id)
        from psycopg.types.json import Jsonb
        conn.execute('''insert into game_launch_scripts(console_id, game_id, steps, images, updated_by, updated_at, profile_version)
                        values (%s,%s,%s,%s,%s,%s,%s) on conflict (console_id, game_id) do update
                        set steps=excluded.steps, images=excluded.images, updated_by=excluded.updated_by,
                            updated_at=excluded.updated_at,profile_version=excluded.profile_version''',
                     (console_id, game_id, Jsonb(steps), Jsonb(images), p.user_id, timeutil.now(), profile_version))
        audit_event(conn, 'console.launch_script_saved', 'consoles', console_id,
                    details={'game_id': str(game_id), 'steps': len(steps), 'images': sorted(images)})
    return {'ok': True, 'steps': steps}


def _evidence(console_id: UUID, code: str) -> str | None:
    """Print do jogo tirado pelo agente no último "Reconhecer" (só se o código bater com o confirmado)."""
    try:
        with tx() as conn:
            ref = console_ref(conn, console_id)
        adapter = get_adapter(ref.method)
        data = (adapter.script_status(ref) or {}).get('data') or {}
    except Exception:
        return None
    shot = data.get('screenshot')
    seen = {data.get('title_id')} | {s.get('title_id') for s in data.get('seen') or [] if isinstance(s, dict)}
    return shot if isinstance(shot, str) and len(shot) < 700_000 and code in seen else None


def _save_title(console_id: UUID, game_id: UUID, body: TitleIn, p: Principal, owner_id: str | None):
    code = body.title_id.upper().split('_')[0]
    verified = body.recognition_token is not None
    receipt = None
    if verified:
        status = _status(console_id, owner_id)
        receipt = status.get('data') or {}
        if (status.get('ok') is not True or status.get('state') == 'connecting'
                or receipt.get('recognition_token') != str(body.recognition_token)
                or receipt.get('game_id') != str(game_id) or receipt.get('title_id') != code
                or receipt.get('title_name') != body.title_name or receipt.get('closed') is not True):
            raise conflict('recognition_receipt_required', 'Resultado não corresponde ao jogo confirmado e fechado.')
    shot = _evidence(console_id, code) if body.from_detection and not verified else None
    with tx(p.user_id) as conn:
        _console(conn, console_id, owner_id)
        if verified:
            _recognition_idle(conn, console_id)
        version = lock_material_version(conn, console_id,
                                       receipt.get('profile_version') if verified else body.expected_profile_version)
        if owner_id is not None:
            require_connection_tested(conn, console_id)
        _linked_game(conn, console_id, game_id)
        if verified:
            _assigned_game(conn, console_id, game_id)
        n = timeutil.now()
        # Código salvo pela equipe já vale como aprovado; pelo proprietário, volta para a conferência da equipe.
        approved = n if owner_id is None else None
        from ..services.catalog import invalidate_after_commit  # import tardio: evita ciclo
        invalidate_after_commit(conn)  # cache do catálogo (card 340 C)
        conn.execute('''insert into game_launch_scripts(console_id, game_id, title_id, title_name, settle_seconds, updated_by, updated_at,
                                                        evidence_png, detected_at, detected_by,
                                                        detection_submitted_at, detection_approved_at, detection_approved_by, detection_notes)
                        values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,null,%s,%s,null) on conflict (console_id, game_id) do update
                        set title_id=excluded.title_id, title_name=excluded.title_name, settle_seconds=excluded.settle_seconds,
                            updated_by=excluded.updated_by, updated_at=excluded.updated_at,
                            profile_version=excluded.profile_version,
                            evidence_png=excluded.evidence_png, detected_at=excluded.detected_at, detected_by=excluded.detected_by,
                            detection_submitted_at=null, detection_approved_at=excluded.detection_approved_at,
                            detection_approved_by=excluded.detection_approved_by, detection_notes=null''',
                     (console_id, game_id, code, (body.title_name if verified else body.title_name.strip())[:120] or None, body.settle_seconds, p.user_id, n,
                      shot, n if body.from_detection else None, p.user_id if body.from_detection else None,
                      approved, p.user_id if approved else None))
        audit_event(conn, 'console.game_title_saved', 'consoles', console_id, details={'game_id': str(game_id), 'title_id': code})
        conn.execute('''update game_launch_scripts set row_name_verified=%s,profile_version=%s
                        where console_id=%s and game_id=%s''', (verified, version, console_id, game_id))
    return {'ok': True, 'title_id': code}


def _submit_detections(console_id: UUID, p: Principal):
    """Proprietário envia os jogos reconhecidos (código + print) para a equipe conferir antes de publicar."""
    from ..services import stripe_readiness
    stripe_token = stripe_readiness.prepare(p.user_id)
    with tx(p.user_id) as conn:
        from ..services import owner_terms
        owner_terms.lock(conn)
        console = _console(conn, console_id, p.user_id)
        require_connection_tested(conn, console_id)
        # Card 504 (QA 23/12): basta um jogo vinculado reconhecido; só os reconhecidos vão para a equipe.
        linked = '''select a.game_id from console_game_assignments a join games g on g.id=a.game_id
                    where a.console_id=%s and a.status in ('active','pending_review') and a.ends_at>%s and g.deleted_at is null'''
        now = timeutil.now()
        if not one(conn, f'''select 1 from game_launch_scripts where console_id=%s and title_id is not null and detected_at is not null
                             and game_id in ({linked}) limit 1''', (console_id, console_id, now)):
            raise conflict('game_not_detected', 'Reconheça pelo menos um jogo antes de enviar.')
        if not owner_payouts.has_pix_key(conn, p.user_id):
            raise conflict('pix_required', 'Cadastre sua chave Pix em Configurações de recebimento antes de enviar o reconhecimento: '
                                           'os repasses são feitos por Pix.')
        stripe_readiness.require(conn, p.user_id, stripe_token)
        sent = conn.execute(f'''update game_launch_scripts set detection_submitted_at=coalesce(detection_submitted_at, %s), detection_notes=null
                                where console_id=%s and title_id is not null and detected_at is not null and detection_approved_at is null
                                  and game_id in ({linked})''', (now, console_id, console_id, now)).rowcount
        if not sent:
            raise conflict('nothing_to_review', 'Nenhum reconhecimento novo para enviar: os jogos já estão aprovados.')
        audit_event(conn, 'owner.detection_submitted', 'consoles', console_id, details={'games': sent})
        from ..services.preparation import notify_staff
        notify_staff(conn, 'staff_incident', {'incidente': 'Proprietário enviou o reconhecimento de jogos para aprovação',
                                              'detalhe': f"Console {console['name']}: confira o print de cada jogo em Detectar jogo no console e aprove ou recuse"},
                     dedupe=f'detection_submit:{console_id}:{int(timeutil.now().timestamp())}', link='/admin/aprovacoes')
    return {'ok': True, 'submitted': sent}


class DetectionReviewIn(BaseModel):
    expected_profile_version: int | None = Field(default=None, ge=0)
    approve: bool
    notes: str = Field(default='', max_length=500)


def _review_detection(console_id: UUID, game_id: UUID, body: DetectionReviewIn, p: Principal):
    with tx(p.user_id) as conn:
        _console(conn, console_id, None)
        lock_material_version(conn, console_id, body.expected_profile_version)
        row = one(conn, 'select title_id from game_launch_scripts where console_id=%s and game_id=%s', (console_id, game_id))
        if not row or not row['title_id']:
            raise conflict('game_not_detected', 'Este jogo ainda não foi reconhecido no console.')
        if not body.approve and len(body.notes.strip()) < 3:
            raise conflict('notes_required', 'Explique ao proprietário o que corrigir.')
        if body.approve:
            from ..services.catalog import invalidate_after_commit  # import tardio: evita ciclo
            invalidate_after_commit(conn)  # cache do catálogo (card 340 C)
            conn.execute('''update game_launch_scripts set detection_approved_at=%s, detection_approved_by=%s, detection_notes=null
                            where console_id=%s and game_id=%s''', (timeutil.now(), p.user_id, console_id, game_id))
        else:
            from ..services.catalog import invalidate_after_commit  # import tardio: evita ciclo
            invalidate_after_commit(conn)  # cache do catálogo (card 340 C)
            conn.execute('''update game_launch_scripts set detection_approved_at=null, detection_approved_by=null,
                            detection_submitted_at=null, detection_notes=%s where console_id=%s and game_id=%s''',
                         (body.notes.strip(), console_id, game_id))
        audit_event(conn, 'console.detection_approved' if body.approve else 'console.detection_rejected', 'consoles', console_id,
                    details={'game_id': str(game_id)})
    return {'ok': True}


def _release_recognition(conn, console_id, token):
    return conn.execute('''update physical_console_devices set recognition_token=null, recognition_claimed_at=null
        where id=(select physical_device_id from consoles where id=%s) and recognition_token=%s''',
                 (console_id, token)).rowcount == 1


def _assigned_game(conn, console_id, game_id):
    game = one(conn, '''select g.id,g.slug,g.title from games g where g.id=%s and g.deleted_at is null
        and exists(select 1 from console_game_assignments a where a.console_id=%s and a.game_id=g.id
          and a.status in ('active','pending_review') and a.ends_at>%s)''', (game_id, console_id, timeutil.now()))
    if not game:
        raise not_found('Jogo não vinculado a este console.')
    return game


def _recognition_idle(conn, console_id):
    # Mesma ordem da capacidade: aliases físicos antes da versão do material.
    conn.execute('''select id from consoles where id in (select public.physical_console_ids(%s))
                    order by id for update''', (console_id,)).fetchall()
    if one(conn, '''select 1 from game_sessions where console_id in (select public.physical_console_ids(%s))
                   and (status in ('ready','active') or agent_cleanup_pending)''', (console_id,)):
        raise conflict('session_active', 'Há uma sessão ativa ou limpeza pendente neste aparelho.')
    if one(conn, '''select 1 from console_preparations p join reservations r on r.id=p.reservation_id
        where p.console_id in (select public.physical_console_ids(%s)) and
        (p.attempt_until>clock_timestamp() or (p.status in ('pending','ready') and r.status in ('confirmed','active')))''', (console_id,)):
        raise conflict('preparing', 'Há um preparo ativo neste aparelho.')
    if one(conn, '''select 1 from reservations where console_id in (select public.physical_console_ids(%s))
        and status in ('pending_payment','confirmed','active') and blocked_until>clock_timestamp()''', (console_id,)):
        raise conflict('reservation_active', 'Há uma reserva ativa neste aparelho.')
    if one(conn, '''select 1 from consoles where id in (select public.physical_console_ids(%s))
                   and deleted_at is null and status<>'maintenance' ''', (console_id,)):
        raise conflict('maintenance_required', 'Coloque todos os cadastros deste aparelho em manutenção.')


def _detect(console_id: UUID, game_id: UUID, owner_id: str | None, start: str = 'auto', recognition_token: UUID | None = None):
    """Reconhecer pelo código do perfil atual no PS4/PS5; senão buscar por nome."""
    if recognition_token is not None:
        # Recupera inclusive resultado abandonado pelo navegador. Indisponível
        # ou em andamento nunca libera a manutenção por passagem de tempo.
        try:
            previous = _status(console_id, owner_id)
        except AppError as error:
            # PS5 pela PSN: leitura passiva só existe com concessão vigente, e a concessão só existe
            # enquanto há trabalho nosso no console. Sem concessão = nada em andamento; as demais
            # recusas (agente inalcançável etc.) continuam parando a fila.
            if error.code != 'operation_lease_required':
                raise
            previous = {}
            # Sem concessão vigente nenhum job nosso pode estar rodando: reivindicação antiga
            # (job que falhou sem limpar) não pode travar o aparelho para sempre.
            with tx() as conn:
                conn.execute('''update physical_console_devices set recognition_token=null, recognition_claimed_at=null
                    where id=(select physical_device_id from consoles where id=%s) and recognition_token is not null
                      and recognition_claimed_at < clock_timestamp() - interval '10 seconds' ''', (console_id,))
        if previous.get('state') == 'connecting':
            raise conflict('recognition_in_progress', 'Há outro trabalho em andamento neste console.')
    with tx() as conn:
        console = _console(conn, console_id, owner_id)
        if owner_id is not None:
            require_connection_tested(conn, console_id)
        game = _linked_game(conn, console_id, game_id)
        if recognition_token is not None:
            _recognition_idle(conn, console_id)
            game = _assigned_game(conn, console_id, game_id)
            claimed = conn.execute('''update physical_console_devices
                set recognition_token=%s, recognition_claimed_at=clock_timestamp()
                where id=(select physical_device_id from consoles where id=%s)
                  and recognition_token is null returning id''', (recognition_token, console_id)).fetchone()
            if not claimed:
                raise conflict('recognition_in_progress', 'Aguarde o resultado do reconhecimento anterior deste aparelho.')
        adapter, ref = _agent(conn, console_id, 'script_test')
        from ..services.settings_store import get_settings
        payload = {'max_tiles': int(get_settings(conn).get('game_detect_max_tiles', 5) or 5)}
        if recognition_token is not None:
            payload.update(row_name_verified=True, recognition_token=str(recognition_token),
                           profile_version=guard_profile(conn, console_id))
            row = ls._row(conn, console_id, game_id)
            if row and row.get('row_name_verified') and row['profile_version'] == payload['profile_version']:
                payload.update(title_name=row['title_name'], title_id=row['title_id'])
        if console['platform_code'] in ('PS4', 'PS5'):
            version = guard_profile(conn, console_id)
            row = ls._row(conn, console_id, game_id)
            # Material antigo não impede reconhecer novamente, nem orienta a busca.
            if recognition_token is None and row and (not version or row['profile_version'] == version):
                code = row['title_id'] or ''
                if ls.TITLE_RE.fullmatch(code) and (console['platform_code'] == 'PS4' or code[:4] in ('PPSA', 'CUSA')):
                    payload['title_id'] = code
        # PS5 reconhece pelo código; nome na tela só quando nenhuma fonte conhece o código (card 520).
        if console['platform_code'] == 'PS5' and recognition_token is None and 'title_id' not in payload:
            from ..services import psapp_inventory
            code = psapp_inventory.known_code(conn, console_id, game_id)
            if code.startswith(('PPSA', 'CUSA')):
                payload['title_id'] = code
    try:
        result = adapter.script_test(ref, {'id': str(game['id']), 'slug': f"detect-{game['slug']}", 'title': game['title'],
                                         'detect': True, **payload, 'start': start})
    except AdapterError as error:
        if recognition_token is not None and (error.code in ('not_implemented', 'not_supported', 'session_active')
                                         or error.code.startswith('operation_')):
            # Recusa de capability ocorre antes do despacho. Timeout é ambíguo
            # e mantém o fence até resultado correspondente, nunca por prazo.
            with tx() as conn:
                _release_recognition(conn, console_id, recognition_token)
        raise _adapter_conflict(error)
    result = jsonable(result)
    data = result.get('data') if isinstance(result.get('data'), dict) else {}
    if recognition_token is not None and result.get('ok') is False and result.get('state') == 'error':
        _log_recognition_failure(console_id, result, recognition_token)
    if (recognition_token is not None and result.get('ok') is False and result.get('state') == 'error'
            and data.get('recognition_token') != str(recognition_token)):
        # Agente atualizado carimba o token antes de iniciar a thread. Uma
        # recusa terminal sem nosso token não iniciou este reconhecimento.
        with tx() as conn:
            _release_recognition(conn, console_id, recognition_token)
    return result


def _delete(console_id: UUID, game_id: UUID, p: Principal, owner_id: str | None):
    with tx(p.user_id) as conn:
        _console(conn, console_id, owner_id)
        from ..services.catalog import invalidate_after_commit  # import tardio: evita ciclo
        invalidate_after_commit(conn)  # cache do catálogo (card 340 C)
        conn.execute('delete from game_launch_scripts where console_id=%s and game_id=%s', (console_id, game_id))
        audit_event(conn, 'console.launch_script_deleted', 'consoles', console_id, details={'game_id': str(game_id)})
    return {'ok': True}


def _agent(conn, console_id: UUID, action: str):
    """Adaptador do console para testar/capturar; nunca com jogador no console."""
    guard_profile(conn, console_id)
    if one(conn, "select 1 from game_sessions where console_id in (select public.physical_console_ids(%s)) and status in ('ready','active')", (console_id,)):
        raise conflict('session_active', 'Há uma sessão de jogo em andamento neste console. Teste o roteiro depois.')
    # Reserva cancelada deixa a preparação 'pending' para trás: só vale a de reserva ainda confirmada.
    if one(conn, """select 1 from console_preparations p join reservations r on r.id=p.reservation_id
                    where p.console_id in (select public.physical_console_ids(%s)) and p.status='pending' and r.status='confirmed'""", (console_id,)):
        raise conflict('preparing', 'O console está sendo preparado para uma reserva. Teste o roteiro depois.')
    ref = console_ref(conn, console_id)
    if not ref.agent_endpoint or ref.method == 'unconfigured':
        raise conflict('agent_required', 'O console ainda não tem conexão aplicada a um agente: conclua a aprovação e o teste de conexão.')
    try:
        adapter = get_adapter(ref.method)
    except AdapterError as e:
        raise conflict(e.code, e.message)
    if not hasattr(adapter, action):
        raise conflict('not_supported', 'O método de conexão deste console não executa roteiros.')
    return adapter, ref


CLEANUP_PENDING_HINT = ('Operação anterior deste console não foi encerrada. '
                        'Um super-administrador deve usar "Liberar console" neste console (Admin > Consoles) e tentar de novo.')


def _adapter_conflict(error):
    """Converte falha do adaptador; trava de limpeza pendente ganha instrução para o usuário."""
    if error.code == 'operation_cleanup_pending':
        return conflict(error.code, CLEANUP_PENDING_HINT)
    return conflict(error.code, error.message)


def _call(fn, *args):
    try:
        return jsonable(fn(*args))
    except AdapterError as e:
        raise _adapter_conflict(e)


def _test(console_id: UUID, game_id: UUID, body: TestIn, owner_id: str | None):
    with tx() as conn:
        _console(conn, console_id, owner_id)
        version = lock_material_version(conn, console_id, body.expected_profile_version)
        if owner_id is not None:
            require_connection_tested(conn, console_id)
        game = _linked_game(conn, console_id, game_id)
        if body.steps is not None:
            if version:
                # Rascunhos explícitos podem ser retestados; jamais buscar o config.json antigo.
                guard_material(conn, console_id, {'profile_version': version, 'steps': body.steps})
            steps, images = ls.validate(body.steps, body.images or {})
            launch = {'steps': steps, 'images': images}
            payload = {'id': str(game['id']), 'slug': game['slug'], 'title': game['title'], 'launch': launch}
        else:
            payload = ls.game_payload(conn, console_id, game)
        payload['start'] = body.start
        if not payload.get('title_id') and not (payload.get('launch') or {}).get('steps'):
            raise conflict('no_script', 'Reconheça o jogo (ou cadastre os passos do roteiro) antes de testar.')
        adapter, ref = _agent(conn, console_id, 'script_test')
    return _call(adapter.script_test, ref, payload)


def _probe_recognition(console_id: UUID, owner_id: str | None):
    with tx() as conn:
        _console(conn, console_id, owner_id)
        ref = console_ref(conn, console_id)
        adapter = get_adapter(ref.method) if ref.method != 'unconfigured' else None
        # Fotografa token e idade ANTES da consulta de rede: uma resposta ociosa
        # antiga não pode liberar um claim feito enquanto consultávamos o agente.
        claim = one(conn, '''select recognition_token,
            recognition_claimed_at < clock_timestamp() - interval '10 seconds' as recoverable
            from physical_console_devices where id=(select physical_device_id from consoles where id=%s)''',
                    (console_id,))
    if adapter is None or not hasattr(adapter, 'script_status'):
        raise conflict('not_supported', 'O método de conexão deste console não executa roteiros.')
    result = _call(adapter.script_status, ref)
    return result, claim


def _log_recognition_failure(console_id: UUID, result: dict, token) -> None:
    """Guarda no banco (audit_logs) o motivo de uma falha de reconhecimento para consulta posterior."""
    data = result.get('data') if isinstance(result.get('data'), dict) else {}
    try:
        with tx() as conn:
            audit_event(conn, 'console.recognition_failed', 'consoles', console_id, details={
                'game_id': data.get('game_id'), 'state': result.get('state'),
                'message': str(result.get('message') or '')[:600], 'recognition_token': str(token) if token else None,
                'safe_to_continue': data.get('safe_to_continue'), 'closed': data.get('closed')})
    except Exception:  # o registro nunca pode atrapalhar o reconhecimento
        pass


def _status(console_id: UUID, owner_id: str | None):
    result, claim = _probe_recognition(console_id, owner_id)
    data = result.get('data') if isinstance(result.get('data'), dict) else {}
    token = claim.get('recognition_token') if claim else None
    matching = token is not None and data.get('recognition_token') == str(token)
    terminal = matching and result.get('state') in ('streaming', 'error')
    abandoned = (token is not None and not matching and claim.get('recoverable') is True
                 and result.get('state') in ('stopped', 'idle', 'streaming', 'error'))
    if terminal and result.get('ok') is False:
        _log_recognition_failure(console_id, result, token)
    if terminal or abandoned:
        with tx() as conn:
            _console(conn, console_id, owner_id)
            _release_recognition(conn, console_id, token)
    return result


def _pair(console_id: UUID, body: PinIn, p: Principal, owner_id: str | None):
    with tx(p.user_id) as conn:
        _console(conn, console_id, owner_id)
        adapter, ref = _agent(conn, console_id, 'secondscreen_pair')
        audit_event(conn, 'console.secondscreen_pair', 'consoles', console_id)
    return _call(adapter.secondscreen_pair, ref, body.pin)


def _screen(console_id: UUID, owner_id: str | None):
    with tx() as conn:
        _console(conn, console_id, owner_id)
        adapter, ref = _agent(conn, console_id, 'screen_snapshot')
    return _call(adapter.screen_snapshot, ref)


# ------------------------------------------------------------------ proprietário
@owner_router.get('/launch-scripts')
def owner_list(console_id: UUID, p: Principal = Depends(enrolled_owner)):
    return _list(console_id, p.user_id)


@owner_router.put('/launch-scripts/{game_id}')
def owner_save(console_id: UUID, game_id: UUID, body: ScriptIn, p: Principal = Depends(enrolled_owner)):
    return _save(console_id, game_id, body, p, p.user_id)


@owner_router.delete('/launch-scripts/{game_id}')
def owner_delete(console_id: UUID, game_id: UUID, p: Principal = Depends(enrolled_owner)):
    return _delete(console_id, game_id, p, p.user_id)


@owner_router.post('/launch-scripts/{game_id}/test')
def owner_test(console_id: UUID, game_id: UUID, body: TestIn, p: Principal = Depends(enrolled_owner)):
    return _test(console_id, game_id, body, p.user_id)


@owner_router.put('/launch-scripts/{game_id}/title')
def owner_title(console_id: UUID, game_id: UUID, body: TitleIn, p: Principal = Depends(enrolled_owner)):
    return _save_title(console_id, game_id, body, p, p.user_id)


@owner_router.post('/launch-scripts/submit')
def owner_submit_detections(console_id: UUID, p: Principal = Depends(enrolled_owner)):
    return _submit_detections(console_id, p)


@owner_router.post('/launch-scripts/{game_id}/detect')
def owner_detect(console_id: UUID, game_id: UUID, body: StartIn | None = None, p: Principal = Depends(enrolled_owner)):
    return _detect(console_id, game_id, p.user_id, (body or StartIn()).start, (body or StartIn()).recognition_token)


@owner_router.get('/launch-test')
def owner_status(console_id: UUID, p: Principal = Depends(enrolled_owner)):
    return _status(console_id, p.user_id)


@owner_router.post('/secondscreen/pair')
def owner_pair(console_id: UUID, body: PinIn, p: Principal = Depends(enrolled_owner)):
    return _pair(console_id, body, p, p.user_id)


@owner_router.post('/screen')
def owner_screen(console_id: UUID, p: Principal = Depends(enrolled_owner)):
    return _screen(console_id, p.user_id)


# ------------------------------------------------------------------ equipe
@admin_router.post('/launch-scripts/recognition/release')
def admin_release_recognition(console_id: UUID, p: Principal = Depends(OPERATOR)):
    result, claim = _probe_recognition(console_id, None)
    if result.get('state') not in ('stopped', 'idle', 'streaming', 'error'):
        raise conflict('recognition_in_progress', 'O agente precisa estar alcançável e sem trabalho em andamento.')
    token = claim.get('recognition_token') if claim else None
    if token is not None and claim.get('recoverable') is not True:
        raise conflict('recognition_in_progress', 'O reconhecimento ainda pode estar sendo despachado. Consulte novamente.')
    with tx(p.user_id) as conn:
        _console(conn, console_id, None)
        released = token is not None and _release_recognition(conn, console_id, token)
        audit_event(conn, 'console.recognition_released', 'consoles', console_id,
                    details={'recognition_token': str(token) if token else None,
                             'released': released, 'agent_state': result.get('state')})
    return {'ok': True, 'released': released}


@admin_router.get('/launch-scripts')
def admin_list(console_id: UUID, p: Principal = Depends(OPERATOR)):
    return _list(console_id, None)


@admin_router.put('/launch-scripts/{game_id}')
def admin_save(console_id: UUID, game_id: UUID, body: ScriptIn, p: Principal = Depends(OPERATOR)):
    return _save(console_id, game_id, body, p, None)


@admin_router.delete('/launch-scripts/{game_id}')
def admin_delete(console_id: UUID, game_id: UUID, p: Principal = Depends(OPERATOR)):
    return _delete(console_id, game_id, p, None)


@admin_router.post('/launch-scripts/{game_id}/test')
def admin_test(console_id: UUID, game_id: UUID, body: TestIn, p: Principal = Depends(OPERATOR)):
    return _test(console_id, game_id, body, None)


@admin_router.put('/launch-scripts/{game_id}/title')
def admin_title(console_id: UUID, game_id: UUID, body: TitleIn, p: Principal = Depends(OPERATOR)):
    return _save_title(console_id, game_id, body, p, None)


@admin_router.post('/launch-scripts/{game_id}/review')
def admin_review_detection(console_id: UUID, game_id: UUID, body: DetectionReviewIn, p: Principal = Depends(OPERATOR)):
    return _review_detection(console_id, game_id, body, p)


@admin_router.post('/launch-scripts/{game_id}/detect')
def admin_detect(console_id: UUID, game_id: UUID, body: StartIn | None = None, p: Principal = Depends(OPERATOR)):
    return _detect(console_id, game_id, None, (body or StartIn()).start, (body or StartIn()).recognition_token)


@admin_router.get('/launch-test')
def admin_status(console_id: UUID, p: Principal = Depends(OPERATOR)):
    return _status(console_id, None)


@admin_router.post('/secondscreen/pair')
def admin_pair(console_id: UUID, body: PinIn, p: Principal = Depends(OPERATOR)):
    return _pair(console_id, body, p, None)


@admin_router.post('/screen')
def admin_screen(console_id: UUID, p: Principal = Depends(OPERATOR)):
    return _screen(console_id, None)
