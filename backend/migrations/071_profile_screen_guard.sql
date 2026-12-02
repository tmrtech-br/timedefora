-- F3B: evidência do preparo e contrato imutável da sessão. Nenhuma reposição F4.
alter table public.console_preparations add column profile_check jsonb;
alter table public.game_sessions
    add column profile_guard_enabled boolean not null default false,
    add column profile_version bigint,
    add column profile_generation bigint,
    add column profile_proof_at timestamptz,
    add column profile_interrupted_at timestamptz,
    add column profile_unavailable_since timestamptz,
    add constraint session_profile_proof_ck check
        (not profile_guard_enabled or (profile_version is not null and profile_version>0
            and profile_generation is not null and profile_generation>=0 and profile_proof_at is not null));
