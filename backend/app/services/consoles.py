"""Ponte entre o banco e a GameBridge (monta ConsoleRef sem expor segredos ao cliente)."""
from ..core import security, timeutil
from ..core.db import audit_event
from ..gamebridge import ConsoleRef


def console_ref(conn, console_id) -> ConsoleRef:
    row = conn.execute(
        """select cfg.*, c.id console_pk, c.name console_name, c.physical_device_id, p.code platform_code, ag.endpoint_url, ag.outbound_token_enc,
                  cd.device_identifier capture_ident, ca.identifier control_ident,
                  not exists (select 1 from consoles same_name
                    where same_name.id<>c.id and same_name.deleted_at is null
                      and btrim(same_name.name)=btrim(c.name)) as console_name_unique
           from consoles c join platforms p on p.id=c.platform_id
           left join console_connection_configs cfg on cfg.console_id=c.id
           left join console_agents ag on ag.id=cfg.agent_id
           left join capture_devices cd on cd.id=cfg.capture_device_id
           left join control_adapters ca on ca.id=cfg.control_adapter_id
           where c.id=%s""", (console_id,)).fetchone()
    token = None
    if row and row['outbound_token_enc']:
        token = security.decrypt(row['outbound_token_enc'])
    ref = ConsoleRef(console_id=str(row['console_pk']) if row else str(console_id), platform_code=row['platform_code'] if row else '',
                      method=(row['method'] if row and row['method'] else 'unconfigured'),
                      agent_endpoint=row['endpoint_url'] if row else None, agent_token=token,
                      internal_host=row['internal_host'] if row else None,
                      capture_device_identifier=row['capture_ident'] if row else None,
                      control_adapter_identifier=row['control_ident'] if row else None,
                      settings={k: row[k] for k in ('physical_device_id', 'resolution', 'fps', 'codec', 'bitrate_kbps', 'low_latency', 'audio_enabled',
                                                       'network_route', 'public_host', 'public_port', 'console_identifier',
                                                        'psn_account_id', 'psn_device_uid', 'standby_after_session',
                                                        'keep_awake_minutes')} if row else {})
    from .settings_store import get_internal_setting, get_settings
    from .profile_guard import profile_target, profile_identity_target
    flags = get_settings(conn)
    ref.settings['console_name'] = row.get('console_name') if row else None
    ref.settings['console_name_unique'] = row.get('console_name_unique') if row else None
    ref.settings['spectator_requires_screen_guard'] = flags.get('spectator_requires_screen_guard') is not False
    ref.settings['central_exclusion_enabled'] = flags.get('ps5_psn_enabled') is True
    if row:
        ref.settings['central_exclusion_context'] = [str(row[k]) for k in
            ('physical_device_id', 'agent_id', 'version', 'method', 'network_route', 'psn_account_id')]
        if row.get('ps5_cloud_binding_id'):
            ref.settings['has_ps5_cloud_binding'] = True
    generation = (get_internal_setting(conn, '_operational_active_leases') or {}).get(ref.console_id)
    if type(generation) is int:
        ref.settings['central_exclusion_generation'] = generation
    if flags.get('console_error_guard_enabled') is True:
        ref.settings['console_error_guard_enabled'] = True
    if flags.get('screen_guard_enabled') is True:
        profile = conn.execute('''select p.*, d.profile_version, d.profile_expired_at
            from physical_console_devices d left join console_profiles p
              on p.physical_device_id=d.id and p.is_current and p.profile_kind='padrao'
            where d.id=%s''', (row['physical_device_id'] if row else None,)).fetchone()
        ref.settings.update(screen_guard_enabled=True, **profile_target(profile), **profile_identity_target(profile))
    return ref


def retire_console(conn, console_id) -> None:
    """Tira do ar e arquiva o console na transação do chamador. Histórico, janelas e tarifa ficam guardados.

    Quem chama já garantiu que não há reserva nem sessão pendente e cuida da liberação no agente após o commit.
    """
    from . import catalog, psapp_cleanup, spectator_consoles
    accounts = psapp_cleanup.linked_accounts(conn, console_id)
    # Solta só o vínculo DESTE console (conta PSN escolhida e jogos). A conta, o login Sony, o PlayStation App e o
    # catálogo do proprietário continuam no cadastro, inclusive para os outros consoles dele.
    # A conta B do multiplayer sai junto (card 609): presa ao console excluído, não servia em nenhum outro.
    conn.execute("""update consoles set deleted_at=%s, is_published=false, status='disabled',
                    owner_requested_psn_account_id=null, owner_pending=owner_pending - 'connection',
                    multiplayer_sale_enabled=false, guest_psn_account_id=null,
                    multiplayer_primary_suspended=false, multiplayer_primary_needs_review=false where id=%s""",
                 (timeutil.now(), console_id))
    spectator_consoles.prune_deleted(conn)
    conn.execute("""update console_game_assignments set status='archived' where console_id=%s
                    and status in ('active','pending_review')""", (console_id,))
    # Libera a conta PSN e os dispositivos: senão a conta seguia "presa" ao console excluído.
    conn.execute("""update console_connection_configs
                    set capture_device_id=null, control_adapter_id=null, psn_account_id=null, psn_device_uid=null,
                        connection_status='unconfigured',
                        -- Com concessão aberta (o agente não confirmou o encerramento), o método fica: sem ele o
                        -- worker não alcança o agente para recuperá-la e o aparelho recadastrado ficaria preso.
                        -- A rota vira 'lan' porque a rota por internet exige a conta PSN que está sendo solta.
                        method=case when open.lease then method else 'unconfigured' end,
                        network_route=case when open.lease then 'lan' else network_route end
                    from (select exists(select 1 from operational_leases
                                        where console_id=%s and released_at is null) lease) open
                    where console_id=%s""", (console_id, console_id))
    psapp_cleanup.release_unused(conn, accounts)  # card 513: último console da conta
    catalog.invalidate_after_commit(conn)


def retire_owner_consoles(conn, owner_id: str, reason: str) -> None:
    """Exclusão do proprietário (superadmin e Perfil): todos os consoles dele, tudo ou nada."""
    rows = conn.execute('select id from consoles where owner_user_id=%s and deleted_at is null order by id for update',
                        (owner_id,)).fetchall()
    for row in rows:
        retire_console(conn, row['id'])
        audit_event(conn, 'console.deleted', 'consoles', row['id'], reason=reason)
