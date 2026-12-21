-- Card 477: configuração privada do provedor de pagamentos.
set local lock_timeout = '3s';
create table public.payment_provider_config (
  id smallint primary key default 1 check (id = 1),
  mp_env text check (mp_env in ('test', 'live')),
  mp_access_token_enc text,
  mp_webhook_secret_enc text,
  key_version text,
  updated_by uuid references public.users(id),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  check ((mp_access_token_enc is null) = (mp_env is null)),
  check ((mp_access_token_enc is null and mp_webhook_secret_enc is null) or key_version is not null)
);
insert into public.payment_provider_config(id) values (1);
create or replace function public.audit_row_change() returns trigger
language plpgsql security definer set search_path = public as $$
declare
  v_old jsonb; v_new jsonb; v_changed text[]; k text;
  v_redact text[] := array['password_hash','code_hash','token_hash','state_hash','code_verifier',
    'totp_secret_enc','secret_reference','credential_hash','secret_enc','outbound_token_enc',
    'credentials_enc','api_key_enc','destination_enc','expected_account_enc',
    'mp_access_token_enc','mp_webhook_secret_enc',
    'full_name','username','email','target_email','provider_email','provider_subject',
    'display_name','public_url','avatar_url','input_bindings','to_address','payload',
    'body','body_text','body_html','technical_context','storage_key'];
begin
  if tg_op in ('UPDATE','DELETE') then v_old := to_jsonb(old); end if;
  if tg_op in ('INSERT','UPDATE') then v_new := to_jsonb(new); end if;
  if tg_op='UPDATE' then
    select array_agg(n.key order by n.key) into v_changed from jsonb_each(v_new) n
      where n.value is distinct from v_old -> n.key and n.key<>'updated_at';
    if v_changed is null then return new; end if;
    if tg_table_name = 'game_sessions' and v_changed <@ array['console_observed_at','agent_video_observed_at']::text[] then return new; end if;
    if tg_table_name = 'console_agents' and v_changed <@ array['last_heartbeat_at']::text[] then return new; end if;
  end if;
  foreach k in array v_redact loop
    if v_old ? k and v_old ->> k is not null then v_old:=jsonb_set(v_old,array[k],'"[REDACTED]"'); end if;
    if v_new ? k and v_new ->> k is not null then v_new:=jsonb_set(v_new,array[k],'"[REDACTED]"'); end if;
  end loop;
  insert into public.audit_logs(source,action,table_name,record_id,actor_user_id,actor_ip,
    request_id,old_data,new_data,changed_fields)
  values ('db_trigger',tg_op,tg_table_name,coalesce(v_new ->> 'id',v_old ->> 'id'),
    nullif(current_setting('app.actor_id',true),'')::uuid,
    nullif(current_setting('app.actor_ip',true),''),nullif(current_setting('app.request_id',true),''),
    v_old,v_new,v_changed);
  return coalesce(new,old);
end $$;


create trigger payment_provider_config_audit after insert or update or delete on public.payment_provider_config
  for each row execute function public.audit_row_change();
create trigger payment_provider_config_updated_at before update on public.payment_provider_config
  for each row execute function public.set_updated_at();
alter table public.payment_provider_config enable row level security;
revoke all on table public.payment_provider_config from public;
do $$ declare r text; begin
  foreach r in array array['anon','authenticated'] loop
    if exists (select 1 from pg_roles where rolname=r) then
      execute format('revoke all on table public.payment_provider_config from %I', r);
    end if;
  end loop;
end $$;
