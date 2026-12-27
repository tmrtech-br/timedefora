-- Card 547: histórico curto (24 h, 1 ponto/min) de CPU, memória e NVENC do PC de cada agente.
-- Somente aditiva. A poda é feita pelo próprio heartbeat.
set local lock_timeout = '3s';

create table public.agent_metric_samples (
    agent_id uuid not null references public.console_agents(id) on delete cascade,
    sampled_at timestamptz not null,
    cpu_pct real,
    ram_pct real,
    nvenc_used integer,
    nvenc_total integer,
    loop_stalls integer,
    sessions integer,
    primary key (agent_id, sampled_at)
);

do $$
declare r text;
begin
  alter table public.agent_metric_samples enable row level security;
  revoke all on table public.agent_metric_samples from public;
  foreach r in array array['anon','authenticated'] loop
    if exists (select 1 from pg_roles where rolname=r) then
      execute format('revoke all on table public.agent_metric_samples from %I', r);
    end if;
  end loop;
end $$;
