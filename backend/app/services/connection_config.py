"""Validação/aplicação compartilhada de conexão (MEL-0068, etapa 4).

As rotas autorizam o papel. O serviço revalida titular, aprovação, proposta e
versão sob lock. Consultas externas PS5 ocorrem entre transações, nunca sob lock.
A estrutura privada 075 só é usada com ps5_psn_enabled literalmente True.
"""
import uuid
import re
from fastapi.encoders import jsonable_encoder
from psycopg import IntegrityError
from psycopg.errors import DeadlockDetected, SerializationFailure
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from ..core import security, timeutil
from ..core.db import all_, insert, one, tx, update
from ..core.errors import AppError, conflict, not_found, unprocessable
from ..gamebridge import get_adapter, method_info
from . import agent_capacity, ps5_discovery, ps5_selection
from .consoles import console_ref
from .settings_store import get_settings
from .ps5_psn import require_ps5_psn

class ConnectionIn(BaseModel):
    method: str
    agent_id: uuid.UUID | None = None
    internal_host: str | None = Field(default=None, max_length=120)
    console_identifier: str | None = None
    discovery_mode: str = 'manual'
    network_route: str = 'lan'               # lan | internet_psn | internet_port_forward
    psn_account_id: uuid.UUID | None = None
    psn_device_uid: str | None = Field(default=None, max_length=160)
    standby_after_session: bool = True
    keep_awake_minutes: int = Field(default=15, ge=0, le=240)
    public_host: str | None = Field(default=None, max_length=253)
    public_port: int | None = Field(default=None, ge=1, le=65535)
    resolution: str = '1080p'
    fps: int = 60
    codec: str = 'h264'
    bitrate_kbps: int = 6000
    low_latency: bool = True
    audio_enabled: bool = True
    capture_device_id: uuid.UUID | None = None
    capture_color_space: str | None = None
    video_encoder: str | None = None
    control_adapter_id: uuid.UUID | None = None
    ps5_option_id: str | None = Field(default=None, max_length=8192)
    ps5_selection_id: uuid.UUID | None = None
    ps5_cloud_option_id: str | None = Field(default=None, max_length=8192)
    ps5_cloud_confirmed: bool = False
    expected_version: int | None = Field(default=None, ge=1)
    reason: str = ''


HOST_RE = re.compile(r'^(?:\d{1,3}\.){3}\d{1,3}$|^[A-Za-z0-9.-]{1,120}$')


def future_paid(conn, console_id=None, assignment_id=None, start=None, end=None) -> list[dict]:
    q = "select id, code, user_id, starts_at, ends_at, status from reservations where status in ('pending_payment','confirmed','active') and ends_at > %s"
    params: list = [timeutil.now()]
    if console_id:
        q += ' and console_id=%s'
        params.append(console_id)
    if assignment_id:
        q += ' and assignment_id=%s'
        params.append(assignment_id)
    if start and end:
        q += ' and starts_at < %s and blocked_until > %s'
        params += [end, start]
    return all_(conn, q, params)


def release_connection(ref) -> None:
    """Encerra a conexão que o agente mantém com o console (melhor esforço).

    Sem isso, excluir ou reconfigurar um console deixava a sessão Remote Play aberta no agente e o PS4
    recusava as próximas conexões ("Another Remote Play session is connected to host").
    """
    if ref is None or ref.method in ('unconfigured', 'simulated'):
        return
    try:
        get_adapter(ref.method).disconnect(ref)
    except Exception:  # agente fora do ar ou método sem agente: nada a liberar daqui
        pass


def apply_connection(cid, body, p, *, owner_user_id=None, approved_proposal=None, only_if_changed=False):
    """Aplica atomicamente; conflitos concorrentes não expõem detalhes do banco."""
    try:
        return _apply_connection(cid, body, p, owner_user_id=owner_user_id,
                                 approved_proposal=approved_proposal, only_if_changed=only_if_changed)
    except (DeadlockDetected, SerializationFailure):
        raise conflict('connection_conflict', 'A configuração entrou em conflito. Recarregue antes de aplicar.') from None


def _apply_connection(cid, body, p, *, owner_user_id=None, approved_proposal=None, only_if_changed=False):
    body = body.model_copy(deep=True)
    snapshot, selection, announcement, fresh_options = _prepare_ps5(cid, body, owner_user_id, approved_proposal)
    cloud_prepared = _prepare_ps5_cloud(cid, body, owner_user_id)
    if body.method not in ('unconfigured', 'remote_play_chiaki', 'remote_play_direct', 'remote_play_native', 'native_remote_play', 'hdmi_capture', 'simulated'):
        raise unprocessable('validation_error', 'Método de conexão inválido.')
    errors = {}
    with tx(p.user_id) as conn:
        if snapshot and snapshot[-1]:
            one(conn, 'select id from psn_accounts where id=%s for update', (snapshot[-1],))
        c = one(conn, 'select c.*, p.code platform_code from consoles c join platforms p on p.id=c.platform_id where c.id=%s for update of c', (cid,))
        if not c:
            raise not_found()
        cfg = one(conn, 'select * from console_connection_configs where console_id=%s for update', (cid,))
        if c.get('multiplayer_sale_enabled'):
            from . import multiplayer
            if not body.psn_account_id or not body.agent_id:
                raise conflict('multiplayer_connection_required', 'Desative o multiplayer antes de remover a conexão PSN.')
            multiplayer.validate_guest(conn, cid, c['guest_psn_account_id'], agent_id=body.agent_id, primary_id=body.psn_account_id)
        _check_application_context(c, cfg, body, owner_user_id, approved_proposal, snapshot)
        info = method_info(body.method)
        if body.method != 'unconfigured' and info['platforms'] and c['platform_code'] not in info['platforms']:
            errors['method'] = f"{info['label']} não é aplicável a {c['platform_code']}."
        if body.method in ('remote_play_chiaki', 'remote_play_direct', 'remote_play_native', 'hdmi_capture', 'native_remote_play') and not body.agent_id:
            errors['agent_id'] = 'Selecione o agente local.'
        if body.network_route not in ('lan', 'internet_psn', 'internet_port_forward'):
            errors['network_route'] = 'Rota de rede inválida.'
        elif body.method == 'remote_play_direct' and body.network_route != 'lan':
            errors['network_route'] = 'O Remote Play direto funciona só na rede local: o PC do agente fica no mesmo lugar do console.'
        elif body.method not in ('remote_play_chiaki', 'remote_play_native') and body.network_route != 'lan':
            errors['network_route'] = 'Acesso pela internet só se aplica ao Remote Play.'
        if body.method == 'remote_play_direct':
            if not (body.internal_host and HOST_RE.match(body.internal_host)):
                errors['internal_host'] = 'Informe o IP do console na rede local (fixe o IP no roteador).'
            if not (body.console_identifier or '').strip():
                errors['console_identifier'] = 'Informe a identificação do console (a mesma usada no config.json do agente, ex.: PS4-118).'
        if body.method == 'remote_play_native':
            if body.network_route == 'internet_port_forward':
                errors['network_route'] = 'Remote Play nativo suporta as rotas LAN e PSN.'
            elif body.network_route == 'lan':
                if not (body.internal_host and HOST_RE.match(body.internal_host)):
                    errors['internal_host'] = 'Informe o IP/hostname do console na rede local.'
                if not (body.console_identifier or '').strip():
                    errors['console_identifier'] = 'Informe a identificação local do console.'
                if body.psn_account_id:
                    account = one(conn, 'select agent_id, status, owner_user_id from psn_accounts where id=%s for share', (body.psn_account_id,))
                    if not account or str(account['agent_id']) != str(body.agent_id) or account['status'] != 'linked':
                        errors['psn_account_id'] = 'Conta PSN deve estar vinculada e pertencer ao agente selecionado.'
                    elif account['owner_user_id'] != c['owner_user_id']:
                        errors['psn_account_id'] = 'A conta PSN e o console precisam ter o mesmo titular.'
            elif body.network_route == 'internet_psn':
                if not body.psn_account_id:
                    errors['psn_account_id'] = 'Selecione uma conta PSN vinculada ao agente.'
                else:
                    account = one(conn, 'select agent_id, status, owner_user_id from psn_accounts where id=%s for share', (body.psn_account_id,))
                    if not account or str(account['agent_id']) != str(body.agent_id) or account['status'] != 'linked':
                        errors['psn_account_id'] = 'Conta PSN deve estar vinculada e pertencer ao agente selecionado.'
                    elif account['owner_user_id'] != c['owner_user_id']:
                        errors['psn_account_id'] = 'A conta PSN e o console precisam ter o mesmo titular.'
                    elif c['platform_code'] == 'PS4' and one(conn, '''select 1 from console_connection_configs cc
                        join consoles cx on cx.id=cc.console_id join platforms pp on pp.id=cx.platform_id
                        where cc.psn_account_id=%s and cc.network_route='internet_psn'
                        and cc.method='remote_play_native' and pp.code='PS4' and cc.console_id<>%s
                        and cx.deleted_at is null''',
                        (body.psn_account_id, cid)):
                        errors['psn_account_id'] = 'Esta conta já está associada a outro PS4 pela internet.'
                if c['platform_code'] == 'PS4':
                    body.psn_device_uid = None
                elif c['platform_code'] == 'PS5':
                    require_ps5_psn(conn, announcement)
                    if body.psn_device_uid:
                        errors['psn_device_uid'] = 'Use a seleção privada do console.'
                    body.psn_device_uid = None
                    body.internal_host, body.console_identifier = None, None
                    body.resolution, body.fps, body.codec, body.bitrate_kbps = '720p', 30, 'h264', 6000
                else:
                    errors['network_route'] = 'Plataforma incompatível com PSN.'
        if body.method == 'remote_play_chiaki':
            if body.network_route == 'lan':
                if not (body.internal_host and HOST_RE.match(body.internal_host)) and body.discovery_mode == 'manual':
                    errors['internal_host'] = 'Informe o IP/hostname interno ou use descoberta na LAN.'
            elif body.network_route == 'internet_port_forward':
                if not (body.public_host and HOST_RE.match(body.public_host)):
                    errors['public_host'] = 'Informe o IP público ou o endereço DDNS do roteador onde o console está.'
            elif body.network_route == 'internet_psn' and not (body.console_identifier or '').strip():
                errors['console_identifier'] = 'Informe a identificação do console (nome ou ID exibido no pareamento PSN).'
        if body.method != 'remote_play_native':
            body.psn_account_id = None
            body.psn_device_uid = None
        if body.network_route != 'lan':
            body.discovery_mode = 'manual'   # descoberta automática só funciona na rede local
        if body.network_route != 'internet_port_forward':
            body.public_host, body.public_port = None, None
        if body.network_route != 'internet_psn':
            body.psn_device_uid = None
            if body.method != 'remote_play_native' or body.network_route != 'lan':
                body.psn_account_id = None
        if body.method == 'hdmi_capture':
            if not body.capture_device_id:
                errors['capture_device_id'] = 'Selecione a capturadora/entrada HDMI.'
            if not body.control_adapter_id:
                errors['control_adapter_id'] = 'HDMI não controla o console: selecione um canal de controle separado.'
        if body.agent_id:
            ag = one(conn, 'select * from console_agents where id=%s', (body.agent_id,))
            if not ag:
                errors['agent_id'] = 'Agente inexistente.'
            elif body.method != 'simulated' and ag['is_simulated']:
                errors['agent_id'] = 'Agente simulado só pode ser usado com o método Simulador.'
        for fk, table in (('capture_device_id', 'capture_devices'), ('control_adapter_id', 'control_adapters')):
            v = getattr(body, fk)
            if v:
                row = one(conn, f'select * from {table} where id=%s', (v,))
                if not row or (body.agent_id and str(row['agent_id']) != str(body.agent_id)):
                    errors[fk] = 'Dispositivo inexistente ou pertencente a outro agente.'
                used = one(conn, f'select console_id from console_connection_configs where {fk}=%s and console_id<>%s', (v, cid))
                if used:
                    errors[fk] = 'Já em uso por outro console (canal físico exclusivo).'
                if fk == 'control_adapter_id' and row and not row['authorized']:
                    errors[fk] = 'Adaptador de controle não marcado como autorizado/compatível.'
        if errors:
            raise unprocessable('validation_error', 'Verifique a configuração.', fields=errors)
        data = body.model_dump(exclude={'reason', 'expected_version', 'ps5_option_id', 'ps5_selection_id',
                                        'ps5_cloud_option_id', 'ps5_cloud_confirmed'})
        connection_fields = ('method', 'agent_id', 'network_route', 'internal_host', 'console_identifier', 'psn_account_id', 'psn_device_uid')
        connection_changed = any(str(cfg.get(k) or '') != str(data.get(k) or '') for k in connection_fields)
        connection_changed = connection_changed or bool(selection) and str(cfg.get('ps5_selection_id')) != str(body.ps5_selection_id)
        connection_changed = connection_changed or bool(cloud_prepared)
        if only_if_changed and not connection_changed and all(cfg.get(k) == v for k, v in data.items()):
            # Mesmo sem reaplicar, aprovação/proposta/versão/conta foram conferidas
            # sob lock. PS5 também exige inventário atual antes de limpar a proposta.
            if selection:
                _revalidate_selection(conn, cid, body, selection, fresh_options, owner_user_id)
            if owner_user_id is not None and approved_proposal is not None:
                conn.execute("update consoles set owner_pending = owner_pending - 'connection' where id=%s", (cid,))
            if c.get('owner_ps5_cloud_binding_id'):
                from . import ps5_cloud
                ps5_cloud.apply_approved_cloud_binding(conn, cid)
            return {'ok': True, 'applied': False}
        _ensure_idle(conn, cid)
        if cfg['method'] != body.method:
            fut = future_paid(conn, console_id=cid)
            if fut:
                raise conflict('affected_reservations', f'{len(fut)} reserva(s) futura(s) neste console. Coloque em manutenção '
                               '(com resolução das reservas) antes de trocar o método.',
                               reservations=[{'code': r['code'], 'starts_at': r['starts_at'].isoformat()} for r in fut])
            insert(conn, 'console_method_changes', {'console_id': cid, 'from_method': cfg['method'], 'to_method': body.method,
                                                    'config_snapshot': Jsonb(jsonable_encoder(cfg)), 'reason': body.reason, 'changed_by': p.user_id})
        ps5_context_changed = c['platform_code'] == 'PS5' and any(
            str(cfg.get(key) or '') != str(data.get(key) or '')
            for key in ('psn_account_id', 'agent_id', 'network_route')
        )
        psn_to_lan = (c['platform_code'] == 'PS5' and cfg['method'] == 'remote_play_native'
                      and cfg.get('network_route') == 'internet_psn'
                      and body.method == 'remote_play_native' and body.network_route == 'lan')
        if owner_user_id is None and ps5_context_changed and selection is None and (_is_ps5(c, body) or psn_to_lan):
            # O console já está bloqueado nesta transação, como na confirmação de reservas.
            paid = [r for r in future_paid(conn, console_id=cid) if r['status'] in ('confirmed', 'active')]
            if paid:
                if psn_to_lan:
                    raise conflict('ps5_route_paid_reservation',
                                   'Há reserva paga futura neste console. Resolva as reservas ou aguarde seu término antes de mudar para a rota LAN.')
                raise conflict('ps5_selection_required_paid_reservation',
                               'Há reserva paga futura neste console. Escolha o PS5 antes de alterar a conta PSN, o agente ou a rota.')
        previous = console_ref(conn, cid) if connection_changed else None
        data['connection_status'] = 'unconfigured' if body.method == 'unconfigured' else 'offline'
        # Qualquer alteração exige nova validação completa.
        data.update({'video_validated_at': None, 'audio_validated_at': None, 'control_validated_at': None,
                     'heartbeat_validated_at': None, 'validated_at': None, 'validated_by': None, 'version': cfg['version'] + 1})
        if connection_changed and body.agent_id != cfg['agent_id']:
            for agent_id in sorted({cfg['agent_id'], body.agent_id} - {None}):
                agent_capacity.lock_agent(conn, agent_id)
            if body.agent_id:
                agent_capacity.validate(conn, body.agent_id, candidate=cid)
        if selection:
            _revalidate_selection(conn, cid, body, selection, fresh_options, owner_user_id)
        elif cfg.get('ps5_selection_id') and get_settings(conn).get('ps5_psn_enabled') is True:
            # A migração 075 só é acessada sob a chave explicitamente ligada.
            conn.execute('update ps5_console_selections set invalidated_at=clock_timestamp() '
                         'where console_id=%s and invalidated_at is null', (cid,))
        cloud_verified = None
        if cloud_prepared:
            from . import ps5_cloud
            cloud_verified = ps5_cloud.verify_prepared_cloud_binding(
                conn, cid, body.psn_account_id, cloud_prepared,
                owner_user_id=owner_user_id, agent_id=body.agent_id,
                require_saved_connection=False,
            )
        if _is_ps5(c, body) and selection is None:
            data['ps5_selection_id'] = None
        unlinked = cfg.get('psn_account_id')
        update(conn, 'console_connection_configs', cfg['id'], data)
        if unlinked and str(unlinked) != str(data.get('psn_account_id')):
            from . import psapp_cleanup
            psapp_cleanup.release_unused(conn, [unlinked])
        if selection:
            if (body.ps5_option_id or str(cfg.get('psn_account_id')) != str(body.psn_account_id)
                    or str(cfg.get('agent_id')) != str(body.agent_id)):
                ps5_selection.persist_resolved_selection(selection['duid'], cid, body.psn_account_id,
                                                        display_name=selection.get('display_name'),
                                                        destination='configuration', conn=conn)
            else:
                conn.execute('update console_connection_configs set ps5_selection_id=%s where console_id=%s',
                             (body.ps5_selection_id, cid))
                from .psapp_inventory import schedule_refresh
                schedule_refresh(conn, body.psn_account_id, cid)
        if cloud_verified:
            from . import ps5_cloud
            try:
                ps5_cloud.persist_verified_cloud_binding(
                    conn, cid, body.psn_account_id, cloud_verified, p,
                    owner_user_id=owner_user_id, check_idle=False,
                    schedule_inventory_refresh=True,
                )
            except IntegrityError:
                raise conflict(
                    'ps5_cloud_binding_conflict',
                    'Este PS5 Cloud já está vinculado a outro aparelho físico ou titular. Confira o cadastro.',
                ) from None
        if owner_user_id is not None and approved_proposal is not None:
            conn.execute("update consoles set owner_pending = owner_pending - 'connection' where id=%s", (cid,))
        if c.get('owner_ps5_cloud_binding_id'):
            from . import ps5_cloud
            ps5_cloud.apply_approved_cloud_binding(conn, cid)
        from .catalog import invalidate_after_commit  # import tardio: evita ciclo
        invalidate_after_commit(conn)  # cache do catálogo (card 340 C)
        conn.execute("update consoles set is_published=false, status=%s where id=%s",
                     ('unconfigured' if body.method == 'unconfigured' else 'offline', cid))
    release_connection(previous)
    return {'ok': True, 'applied': True}


def _signature(c, cfg):
    return (cfg['version'], str(c.get('owner_user_id')), str(c.get('physical_device_id')),
            str(c.get('owner_onboarding_agent_id')), str(c.get('owner_requested_psn_account_id')),
            str(c.get('owner_approved_at')), c.get('owner_review_status'), c.get('owner_pending'),
            c.get('platform_code'), c.get('deleted_at'), c.get('guest_psn_account_id'))


def _check_application_context(c, cfg, body, owner_user_id, approved_proposal, snapshot):
    if not c or c.get('deleted_at') is not None or not cfg:
        raise not_found()
    if ((body.expected_version is not None and cfg['version'] != body.expected_version)
            or (snapshot is not None and _signature(c, cfg) != snapshot)):
        raise conflict('connection_version_conflict', 'A configuração mudou. Recarregue antes de aplicar.')
    if owner_user_id is not None:
        if str(c.get('owner_user_id')) != str(owner_user_id):
            raise not_found()
        agent = c.get('owner_onboarding_agent_id') or cfg.get('agent_id')
        account = c.get('owner_requested_psn_account_id') or cfg.get('psn_account_id')
        if (not c.get('owner_approved_at') or c.get('owner_review_status') != 'approved'
                or not agent or str(body.agent_id) != str(agent)
                or (body.network_route == 'internet_psn' and str(body.psn_account_id) != str(account))
                or (body.network_route != 'internet_psn' and body.psn_account_id is not None)
                or (c.get('owner_pending') or {}).get('connection') != approved_proposal):
            raise conflict('configuration_pending_review', 'A configuração precisa de aprovação atualizada.')
        if approved_proposal and any(str(getattr(body, k, None)) != str(v)
                                     for k, v in approved_proposal.items()):
            raise conflict('configuration_pending_review', 'Aplique somente a proposta aprovada.')


def _ensure_idle(conn, cid):
    # Mesma ordem da aquisição: configuração e concessão não podem se ultrapassar.
    ledger = one(conn, "select to_regclass('public.operational_leases') ledger", ())
    if ledger and ledger.get('ledger'):
        conn.execute('select pg_advisory_xact_lock(680205)')
        busy = one(conn, '''select ceil(extract(epoch from l.expires_at-clock_timestamp()))::int wait
                from operational_lease_resources r join operational_leases l on l.generation=r.generation
                join consoles c on r.resource='physical:'||c.physical_device_id::text where c.id=%s''', (cid,))
        if busy:
            wait = busy['wait']   # estimativa: validade da concessão; vencida, não há prazo a prometer
            extra = {'retry_after': wait} if wait > 0 else {}
            raise conflict('operation_busy', 'O console ainda está finalizando o que fazia antes. '
                           f"Aguarde {f'{wait} segundos' if wait > 0 else 'alguns segundos'} e tente novamente.", **extra)
    if one(conn, "select 1 from game_sessions where console_id in (select public.physical_console_ids(%s)) "
                 "and status in ('ready','active')", (cid,)):
        raise conflict('active_session', 'Não é possível alterar a conexão durante uma sessão de jogo.')
    if one(conn, "select 1 from console_diagnostic_runs where console_id in (select public.physical_console_ids(%s)) "
                 "and status in ('queued','running','cancelling')", (cid,)):
        raise conflict('diagnostic_running', 'Aguarde o encerramento do diagnóstico antes de alterar a conexão.')
    if one(conn, "select 1 from console_preparations cp join reservations r on r.id=cp.reservation_id "
                 "where cp.console_id in (select public.physical_console_ids(%s)) "
                 "and (cp.attempt_until > clock_timestamp() or (cp.status='ready' "
                 "and r.status in ('confirmed','active') and r.ends_at > clock_timestamp()))", (cid,)):
        raise conflict('preparation_running', 'Aguarde o encerramento do preparo antes de alterar a conexão.')


def _is_ps5(c, body):
    return (c['platform_code'] == 'PS5' and body.method == 'remote_play_native'
            and body.network_route == 'internet_psn')


def _selection_row(conn, cid, body, c):
    row = one(conn, 'select * from ps5_console_selections where id=%s for share', (body.ps5_selection_id,))
    if (not row or row['invalidated_at'] is not None or str(row['console_id']) != str(cid)
            or str(row['psn_account_id']) != str(body.psn_account_id)
            or str(row['physical_device_id']) != str(c['physical_device_id'])
            or str(row['owner_user_id']) != str(c['owner_user_id'])):
        raise conflict('ps5_selection_invalid', 'Seleção inválida. Consulte os consoles novamente.')
    return row


def _prepare_ps5(cid, body, owner_user_id, approved_proposal):
    with tx() as conn:
        c = one(conn, 'select c.*, p.code platform_code from consoles c join platforms p on p.id=c.platform_id where c.id=%s', (cid,))
        cfg = one(conn, 'select * from console_connection_configs where console_id=%s', (cid,))
        _check_application_context(c, cfg, body, owner_user_id, approved_proposal, None)
        snapshot = _signature(c, cfg)
        if not _is_ps5(c, body):
            if body.ps5_option_id or body.ps5_selection_id:
                raise unprocessable('ps5_selection_invalid', 'Seleção PS5 só se aplica à rota nativa PS5 PSN.')
            return snapshot, None, None, []
        if body.psn_device_uid:
            # O payload legado com DUID bruto continua sendo erro de validação,
            # inclusive com a chave desligada; nunca chega ao inventário privado.
            raise unprocessable('validation_error', 'Selecione agente, conta e uma opção privada PS5.',
                                fields={'network_route': 'Para PS5 pela PSN, utilize a seleção privada do console.'})
        require_ps5_psn(conn, ps5_discovery._CONTRACT)
        if not body.agent_id or not body.psn_account_id:
            raise unprocessable('validation_error', 'Selecione agente, conta e uma opção privada PS5.')
        if not body.ps5_option_id and not body.ps5_selection_id:
            if owner_user_id is not None or body.ps5_cloud_option_id:
                raise unprocessable('ps5_selection_required', 'Escolha o console PS5 antes de aplicar e testar.')
            return snapshot, None, ps5_discovery._CONTRACT, []
        if body.ps5_option_id and body.ps5_selection_id:
            raise unprocessable('ps5_selection_required', 'Informe uma única seleção privada PS5.')
        if body.ps5_option_id:
            duid = ps5_discovery.resolve_option(body.ps5_option_id, cid, body.psn_account_id,
                                               owner_user_id=owner_user_id, conn=conn, agent_id=body.agent_id)
            selection = {'duid': duid, 'row': None}
        else:
            row = _selection_row(conn, cid, body, c)
            try:
                duid = security.decrypt(row['device_identity_enc'])
                if re.fullmatch(r'[0-9a-f]{64}', duid) is None:
                    raise ValueError()
            except Exception:
                raise conflict('ps5_selection_invalid', 'Seleção inválida. Consulte os consoles novamente.') from None
            selection = {'duid': duid, 'row': row}
        # O anúncio precisa vir do agente efetivamente selecionado.
        context, account = ps5_discovery._context(conn, cid, body.psn_account_id, owner_user_id, agent_id=body.agent_id)
        if str(context['agent_id']) != str(body.agent_id):
            raise conflict('ps5_context_changed', 'O agente do cadastro mudou. Consulte novamente.')
        target = ps5_discovery._agent_target(conn, body.agent_id)
    try:
        announcement = ps5_discovery._agent_request(target, '/', 'GET')
    except Exception:
        raise AppError(502, 'ps5_discovery_failed', 'Não foi possível validar o agente PS5.') from None
    with tx() as conn:
        require_ps5_psn(conn, announcement)
    # Descoberta reutiliza a autenticação existente e revalida o contexto após HTTP.
    fresh_options = ps5_discovery.discover(cid, body.psn_account_id, owner_user_id=owner_user_id, agent_id=body.agent_id)['options']
    return snapshot, selection, announcement, fresh_options


def _prepare_ps5_cloud(cid, body, owner_user_id):
    from . import ps5_cloud
    if not body.ps5_cloud_option_id:
        # R1: alteração unificada que invalidaria vínculo Cloud ativo (ex.: desativar, desvincular conta,
        # trocar conta PSN ou trocar agente) não pode contornar suspensão Cloud ativa.
        # Só consulta ps5_cloud_bindings quando o console é PS5 e já possui referência Cloud salva.
        must_check_suspension = False
        with tx() as conn:
            c = one(conn, 'select c.*, p.code platform_code from consoles c join platforms p on p.id=c.platform_id where c.id=%s', (cid,))
            cfg = one(conn, 'select * from console_connection_configs where console_id=%s', (cid,))
            has_binding_ref = bool(
                c and c.get('platform_code') == 'PS5'
                and ((cfg or {}).get('ps5_cloud_binding_id') or c.get('owner_ps5_cloud_binding_id'))
            )
            if has_binding_ref and ps5_cloud._table_exists(conn):
                existing = one(
                    conn,
                    'select psn_account_id from ps5_cloud_bindings where console_id=%s and invalidated_at is null limit 1',
                    (cid,),
                )
                if existing:
                    effective_psn = (
                        body.psn_account_id
                        if body.method == 'remote_play_native' and body.network_route in ('internet_psn', 'lan')
                        else None
                    )
                    psn_invalidates = str(effective_psn or '') != str(existing['psn_account_id'])
                    agent_invalidates = (
                        cfg is not None
                        and cfg.get('agent_id') is not None
                        and str(body.agent_id or '') != str(cfg['agent_id'])
                    )
                    must_check_suspension = psn_invalidates or agent_invalidates
        if must_check_suspension:
            ps5_cloud._check_no_active_suspension(None, cid)
        return None
    if owner_user_id is not None:
        raise unprocessable('ps5_cloud_invalid', 'A confirmação Cloud do proprietário deve ser enviada na proposta.')
    with tx() as conn:
        c = one(conn, 'select p.code platform_code from consoles c join platforms p on p.id=c.platform_id where c.id=%s and c.deleted_at is null', (cid,))
    if not c:
        raise not_found()
    if c['platform_code'] != 'PS5' or body.method in ('unconfigured', 'simulated') or not body.psn_account_id:
        raise unprocessable('ps5_cloud_invalid', 'Vínculo Cloud só se aplica a PS5 com conta PSN vinculada.')
    return ps5_cloud.prepare_cloud_binding(
        cid, body.psn_account_id, body.ps5_cloud_option_id, body.ps5_cloud_confirmed,
        owner_user_id=None, agent_id=body.agent_id,
    )


def _revalidate_selection(conn, cid, body, selection, fresh_options, owner_user_id):
    c, account = ps5_discovery._context(conn, cid, body.psn_account_id, owner_user_id, lock=True, agent_id=body.agent_id)
    if str(c['agent_id']) != str(body.agent_id):
        raise conflict('ps5_context_changed', 'O agente do cadastro mudou. Consulte novamente.')
    if selection['row'] is not None:
        current = _selection_row(conn, cid, body, c)
        if current != selection['row']:
            raise conflict('ps5_selection_invalid', 'A seleção mudou. Consulte os consoles novamente.')
    else:
        # Também exige que a opção original ainda esteja íntegra e dentro da validade.
        if ps5_discovery.resolve_option(body.ps5_option_id, cid, body.psn_account_id,
                                       owner_user_id=owner_user_id, conn=conn, agent_id=body.agent_id) != selection['duid']:
            raise conflict('ps5_selection_invalid', 'A seleção mudou. Consulte os consoles novamente.')
    for option in fresh_options:
        if option.get('option_id') and option.get('remoteplay_enabled') is True:
            duid = ps5_discovery.resolve_option(option['option_id'], cid, body.psn_account_id,
                                               owner_user_id=owner_user_id, conn=conn, agent_id=body.agent_id)
            if duid == selection['duid']:
                selection['display_name'] = option.get('name')
                return
    raise conflict('ps5_selection_invalid', 'Console indisponível ou Uso Remoto desabilitado. Consulte novamente.')


def validate_proposal(conn, cid, row, body, account_id, owner_user_id):
    """Valida e persiste apenas a proposta; não aplica nem permite escolher agente."""
    data = body.model_dump(exclude={'expected_version', 'ps5_option_id', 'ps5_selection_id',
                                    'ps5_cloud_option_id', 'ps5_cloud_confirmed'})
    if body.network_route == 'lan':
        if get_settings(conn).get('ps5_psn_enabled') is not True:
            raise unprocessable('validation_error', 'A configuração LAN do proprietário ainda não está disponível.')
        if (row['platform_code'] not in ('PS4', 'PS5') or body.ps5_option_id or body.ps5_selection_id
                or not body.internal_host or not HOST_RE.fullmatch(body.internal_host)
                or not (body.console_identifier or '').strip()):
            raise unprocessable('validation_error', 'Informe o endereço e a identificação LAN, sem seleção PS5 PSN.')
        if body.expected_version is not None:
            cfg = one(conn, 'select version from console_connection_configs where console_id=%s for update', (cid,))
            if not cfg or cfg['version'] != body.expected_version:
                raise conflict('connection_version_conflict', 'A configuração mudou. Recarregue antes de salvar.')
        return data
    cfg = None
    if body.expected_version is not None or row['platform_code'] == 'PS5':
        if row['platform_code'] == 'PS5':
            require_ps5_psn(conn, ps5_discovery._CONTRACT)
            if not account_id or bool(body.ps5_option_id) == bool(body.ps5_selection_id):
                raise unprocessable('ps5_selection_required', 'Vincule a conta e escolha o console PS5.')
        cfg = one(conn, 'select * from console_connection_configs where console_id=%s for update', (cid,))
        if body.expected_version is not None and cfg['version'] != body.expected_version:
            raise conflict('connection_version_conflict', 'A configuração mudou. Recarregue antes de salvar.')
    if row['platform_code'] == 'PS5':
        if body.ps5_selection_id:
            context, account = ps5_discovery._context(conn, cid, account_id, owner_user_id, lock=True)
            proposed = ((row.get('owner_pending') or {}).get('connection') or {}).get('ps5_selection_id')
            if str(body.ps5_selection_id) not in {str(cfg.get('ps5_selection_id')), str(proposed)}:
                raise conflict('ps5_selection_invalid', 'Seleção inválida. Consulte os consoles novamente.')
            ref = ConnectionIn(method='remote_play_native', psn_account_id=account_id,
                               ps5_selection_id=body.ps5_selection_id)
            selection_id = _selection_row(conn, cid, ref, context)['id']
        elif cfg.get('ps5_selection_id'):
            # A 075 admite uma associação ativa por cadastro. Reutilizar a mesma
            # identidade preserva o aplicado; uma divergência exige conferir o físico.
            duid = ps5_discovery.resolve_option(body.ps5_option_id, cid, account_id,
                                               owner_user_id=owner_user_id, conn=conn)
            context, account = ps5_discovery._context(conn, cid, account_id, owner_user_id, lock=True)
            ref = ConnectionIn(method='remote_play_native', psn_account_id=account_id,
                               ps5_selection_id=cfg['ps5_selection_id'])
            selection = _selection_row(conn, cid, ref, context)
            try:
                same = security.decrypt(selection['device_identity_enc']) == duid
            except Exception:
                same = False
            if not same:
                raise conflict('ps5_selection_conflict', 'Confira o vínculo físico antes de trocar o aparelho PS5.')
            selection_id = cfg['ps5_selection_id']
            conn.execute('update consoles set owner_ps5_selection_id=%s where id=%s', (selection_id, cid))
        else:
            result = ps5_selection.persist_selection(body.ps5_option_id, cid, account_id,
                                                     owner_user_id=owner_user_id, conn=conn)
            selection_id = result['selection_id']
        data['ps5_selection_id'] = str(selection_id)
        if not body.ps5_option_id:
            from .psapp_inventory import schedule_refresh
            schedule_refresh(conn, account_id, cid)
        data.update(resolution='720p', fps=30, bitrate_kbps=6000)
    elif row['platform_code'] != 'PS4':
        raise unprocessable('validation_error', 'Selecione um console PlayStation compatível.')
    elif body.ps5_option_id or body.ps5_selection_id:
        raise unprocessable('ps5_selection_invalid', 'O PS4 utiliza o console principal da conta.')
    return data
