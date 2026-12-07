-- MEL-0096: catálogo interno de nomes PS4/PS5; nenhuma credencial é armazenada.
create table if not exists public.game_title_catalog (
    id uuid primary key default gen_random_uuid(),
    name text not null check (length(btrim(name)) between 1 and 500),
    name_folded text not null check (length(btrim(name_folded)) > 0),
    source text not null check (source in ('igdb','rawg','import')),
    external_id text not null check (length(external_id) between 1 and 200),
    platforms text[] not null default '{}'
      check (platforms <@ array['PS4','PS5']::text[]),
    updated_at timestamptz not null default now(),
    unique(source, external_id)
);
-- O projeto não usa pg_trgm. Trecho usa ILIKE paginado, sem extensão nova.
create index if not exists game_title_catalog_name_prefix_idx
    on public.game_title_catalog(name_folded text_pattern_ops);
alter table public.game_title_catalog enable row level security;
revoke all on table public.game_title_catalog from public;
do $$
declare role_name text;
begin
    foreach role_name in array array['anon','authenticated'] loop
        if exists(select 1 from pg_roles where rolname=role_name) then
            execute format('revoke all on table public.game_title_catalog from %I', role_name);
        end if;
    end loop;
end $$;
