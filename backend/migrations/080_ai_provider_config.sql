-- =====================================================================
-- 080 — Configuração do assistente de IA (MEL-0086 Fase 1)
-- Tabela singleton (uma linha), chave cifrada (api_key_enc) mascarada
-- na auditoria, RLS habilitado e acesso revogado para anon/authenticated.
-- =====================================================================

create table if not exists public.ai_provider_config (
  id                  smallint primary key default 1 check (id = 1),
  provider            text not null default 'openai'
                        check (provider in ('openai', 'anthropic', 'codex', 'llama')),
  model               text not null default '' check (char_length(model) <= 120),
  endpoint            text not null default ''
                        check (char_length(endpoint) <= 500
                               and (endpoint = '' or (
                                 endpoint ~* '^https://.+'
                                 and endpoint !~ '[?#]'
                                 and endpoint !~* '^https://[^/]*@'
                               ))
                               and (provider <> 'llama' or (
                                 endpoint ~* '^https://.+'
                                 and endpoint !~ '[?#]'
                                 and endpoint !~* '^https://[^/]*@'
                               ))),
  system_prompt       text not null default '' check (char_length(system_prompt) <= 8000),
  enabled             boolean not null default false,
  api_key_enc         text,
  retention_days      integer not null default 5 check (retention_days between 1 and 365),
  daily_message_limit integer not null default 30 check (daily_message_limit between 1 and 1000),
  updated_by          uuid references public.users(id),
  created_at          timestamptz not null default now(),
  updated_at          timestamptz not null default now()
);

comment on table public.ai_provider_config is
  'Configuração única do provedor de IA (sem histórico/chat na Fase 1).';

insert into public.ai_provider_config (id)
values (1)
on conflict (id) do nothing;

-- Inclui api_key_enc na lista de colunas sensíveis mascaradas pelo trigger de auditoria.
create or replace function public.audit_row_change() returns trigger
language plpgsql security definer set search_path = public as $$
declare
  v_old jsonb; v_new jsonb; v_changed text[]; k text;
  v_redact text[] := array['password_hash','code_hash','token_hash','state_hash','code_verifier',
                           'totp_secret_enc','secret_reference','credential_hash','secret_enc',
                           'outbound_token_enc','credentials_enc','api_key_enc'];
begin
  if tg_op in ('UPDATE','DELETE') then v_old := to_jsonb(old); end if;
  if tg_op in ('INSERT','UPDATE') then v_new := to_jsonb(new); end if;
  if tg_op = 'UPDATE' then
    select array_agg(n.key order by n.key) into v_changed
      from jsonb_each(v_new) n
     where n.value is distinct from v_old -> n.key and n.key <> 'updated_at';
    if v_changed is null then return new; end if;   -- nada mudou de fato
  end if;
  foreach k in array v_redact loop
    if v_old ? k and v_old ->> k is not null then v_old := jsonb_set(v_old, array[k], '"[REDACTED]"'); end if;
    if v_new ? k and v_new ->> k is not null then v_new := jsonb_set(v_new, array[k], '"[REDACTED]"'); end if;
  end loop;
  insert into public.audit_logs(source, action, table_name, record_id, actor_user_id, actor_ip,
                                request_id, old_data, new_data, changed_fields)
  values ('db_trigger', tg_op, tg_table_name, coalesce(v_new ->> 'id', v_old ->> 'id'),
          nullif(current_setting('app.actor_id', true), '')::uuid,
          nullif(current_setting('app.actor_ip', true), ''),
          nullif(current_setting('app.request_id', true), ''),
          v_old, v_new, v_changed);
  return coalesce(new, old);
end $$;

drop trigger if exists ai_provider_config_audit on public.ai_provider_config;
create trigger ai_provider_config_audit
  after insert or update or delete on public.ai_provider_config
  for each row execute function public.audit_row_change();

drop trigger if exists ai_provider_config_updated_at on public.ai_provider_config;
create trigger ai_provider_config_updated_at
  before update on public.ai_provider_config
  for each row execute function public.set_updated_at();

alter table public.ai_provider_config enable row level security;
revoke all on table public.ai_provider_config from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'anon') then
    execute 'revoke all on table public.ai_provider_config from anon, authenticated';
  end if;
end $$;
