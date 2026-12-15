"""Keep explicit PS5 permissions valid without transferring consent by name/code."""


def prune_deleted(conn):
    # One transactional update, including the current deletion. No stale snapshot
    # read/modify/write: concurrent admin settings retain their row serialization.
    # Only remove permissions; a new identity always needs explicit authorization.
    conn.execute('''with saved_settings as materialized (
        select key,value from global_settings where key='spectator_console_ids'
        and jsonb_typeof(value)='array' for update),
        cleaned as (select s.key,coalesce((select jsonb_agg(item.value order by item.ordinality)
            from jsonb_array_elements(s.value) with ordinality item(value,ordinality)
            join consoles c on c.id::text=(item.value#>>'{}')
            join platforms p on p.id=c.platform_id and p.code='PS5'
            where c.deleted_at is null),'[]'::jsonb) value from saved_settings s)
        update global_settings s set value=cleaned.value from cleaned
        where s.key=cleaned.key and s.value is distinct from cleaned.value''')


def warning(console, cfg):
    if (console['platform_code'] == 'PS5' and cfg.get('spectator_mode_enabled') is True
            and str(console['id']) not in cfg.get('spectator_console_ids', [])):
        return ('Este console não está liberado para espectadores, mesmo com uma sessão ativa. '
                'Deseja permitir espectadores? Peça a um superadministrador para selecionar este '
                'console em Parâmetros → Modo Espectador. Recriar o cadastro não transfere a liberação anterior.')
    return None
