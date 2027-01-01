-- Card 678: obrigações e vínculos explícitos, sem atribuir identidade ao legado.
set local lock_timeout='3s';

create table public.refund_obligations (
  id uuid primary key default gen_random_uuid(),
  payment_id uuid not null references public.payments(id) on delete restrict,
  reservation_id uuid not null references public.reservations(id) on delete restrict,
  incident_id uuid references public.service_incidents(id) on delete restrict,
  amount_due_cents integer not null check (amount_due_cents > 0),
  created_at timestamptz not null default now(),
  unique (id, payment_id)
);
create unique index refund_obligations_incident_unique on public.refund_obligations(incident_id)
  where incident_id is not null;

create function public.refund_obligation_immutable() returns trigger
language plpgsql set search_path=pg_catalog,public as $$
begin
  raise exception 'refund obligation is immutable';
end $$;
create trigger refund_obligation_immutable before update or delete on public.refund_obligations
  for each row execute function public.refund_obligation_immutable();

alter table public.refunds add column obligation_id uuid references public.refund_obligations(id) on delete restrict;
alter table public.refunds add column legacy_uncertain boolean not null default true;
create index refunds_obligation_idx on public.refunds(obligation_id) where obligation_id is not null;

create table public.refund_obligation_resolutions (
  id uuid primary key default gen_random_uuid(),
  obligation_id uuid not null references public.refund_obligations(id) on delete restrict,
  payment_id uuid not null references public.payments(id) on delete restrict,
  resolved_by uuid not null references public.users(id) on delete restrict,
  reason text not null check (length(btrim(reason)) >= 5),
  provider_evidence text not null check (length(btrim(provider_evidence)) >= 3),
  provider_evidence_at timestamptz not null,
  provider_amount_cents integer not null check (provider_amount_cents > 0),
  created_at timestamptz not null default now(),
  unique (obligation_id),
  unique (payment_id, provider_evidence),
  foreign key (obligation_id, payment_id) references public.refund_obligations(id, payment_id) on delete restrict
);
create trigger refund_obligation_resolution_immutable before update or delete on public.refund_obligation_resolutions
  for each row execute function public.refund_obligation_immutable();

create table public.refund_external_uncertainties (
  payment_id uuid primary key references public.payments(id) on delete restrict,
  detected_at timestamptz not null default now(),
  cleared_at timestamptz,
  check (cleared_at is null or cleared_at >= detected_at)
);

-- Uma tentativa em trânsito por obrigação; várias parciais concluídas são permitidas.
create unique index refunds_obligation_pending_unique on public.refunds(obligation_id)
  where obligation_id is not null and status in ('requested','processing');
-- Uma confirmação do provedor não pode cobrir duas obrigações do mesmo pagamento.
create unique index refunds_obligation_provider_unique on public.refunds(payment_id, provider_refund_id)
  where obligation_id is not null and provider_refund_id is not null and status='completed';

create function public.refund_validate_obligation() returns trigger
language plpgsql set search_path=pg_catalog,public as $$
declare obligation public.refund_obligations%rowtype;
begin
  if tg_op='UPDATE' and old.obligation_id is not null and
      new.obligation_id is distinct from old.obligation_id then
    raise exception 'refund obligation link is immutable';
  end if;
  if new.obligation_id is null then return new; end if;
  select * into obligation from public.refund_obligations where id=new.obligation_id;
  if not found or obligation.payment_id is distinct from new.payment_id or
      (new.incident_id is not null and obligation.incident_id is distinct from new.incident_id) then
    raise exception 'refund obligation link is invalid';
  end if;
  return new;
end $$;
create trigger refund_validate_obligation before insert or update on public.refunds
  for each row execute function public.refund_validate_obligation();

do $$
declare t text; r text;
begin
  foreach t in array array['refund_obligations','refund_obligation_resolutions','refund_external_uncertainties'] loop
    execute format('alter table public.%I enable row level security', t);
    execute format('revoke all on table public.%I from public', t);
    foreach r in array array['anon','authenticated'] loop
      if exists(select 1 from pg_roles where rolname=r) then
        execute format('revoke all on table public.%I from %I', t, r);
      end if;
    end loop;
  end loop;
end $$;
