-- Card 683 P3: evidências e substituições auditáveis sem alterar fotografias históricas.
set local lock_timeout='3s';
create table public.streamer_review_basis (
  hold_id uuid primary key references public.streamer_review_holds(id) on delete restrict,
  basis text not null check (basis in ('general','bank_dispute','unknown')),
  evidence jsonb not null,
  created_at timestamptz not null default now()
);
-- A migração 153 não registrou todos os fatos iniciais. Não se infere ausência de estorno.
insert into public.streamer_review_basis(hold_id,basis,evidence)
select id, case when original_basis='bank_dispute' then 'bank_dispute' else 'unknown' end,
       jsonb_build_object('source','legacy_153','original_basis',original_basis)
from public.streamer_review_holds;

create table public.streamer_review_calendar_corrections (
  id uuid primary key default gen_random_uuid(),
  hold_id uuid not null references public.streamer_review_holds(id) on delete restrict,
  holidays jsonb not null check (jsonb_typeof(holidays)='array'),
  actor_user_id uuid not null references public.users(id) on delete restrict,
  reason text not null check (length(btrim(reason)) between 5 and 200),
  created_at timestamptz not null default now()
);
create index streamer_review_calendar_corrections_idx on public.streamer_review_calendar_corrections(hold_id,created_at desc,id desc);
create table public.streamer_review_auto_releases (
  hold_id uuid primary key references public.streamer_review_holds(id) on delete restrict,
  due_date date not null,
  original_basis text not null,
  cause text not null,
  released_at timestamptz not null default now()
);
create function public.streamer_review_basis_record() returns trigger language plpgsql set search_path=pg_catalog,public as $$
declare charged boolean; reversed boolean; failed boolean;
begin
 select exists(select 1 from public.streamer_commissions c join public.payments p on p.reservation_id=c.reservation_id
               where c.id=new.commission_id and not p.is_duplicate and p.status='charged_back'
                     and not ('chargeback'=any(c.released_causes))),
        exists(select 1 from public.streamer_commissions c join public.payments p on p.reservation_id=c.reservation_id
               where c.id=new.commission_id and not p.is_duplicate and p.status='refunded'
                     and not ('provider_reversal'=any(c.released_causes))),
        exists(select 1 from public.streamer_commissions c join public.payments p on p.reservation_id=c.reservation_id
               join public.refunds rf on rf.payment_id=p.id where c.id=new.commission_id and not p.is_duplicate
               and rf.status='failed' and not (('failed_refund:'||rf.id::text)=any(c.released_causes)))
 into charged,reversed,failed;
 insert into public.streamer_review_basis(hold_id,basis,evidence)
 values(new.id,case when charged or reversed or failed then 'bank_dispute' else 'general' end,
        jsonb_build_object('source','hold_open','chargeback',charged,'provider_reversal',reversed,'failed_refund',failed));
 return new;
end $$;
revoke execute on function public.streamer_review_basis_record() from public;
create trigger streamer_review_basis_record after insert on public.streamer_review_holds
 for each row execute function public.streamer_review_basis_record();
do $$ declare t text; r text; begin
 foreach t in array array['streamer_review_basis','streamer_review_calendar_corrections','streamer_review_auto_releases'] loop
   execute format('alter table public.%I enable row level security', t);
   execute format('revoke all on table public.%I from public', t);
   execute format('create trigger %I before update or delete on public.%I for each row execute function public.streamer_review_history_immutable()',t||'_immutable',t);
   foreach r in array array['anon','authenticated'] loop
     if exists(select 1 from pg_roles where rolname=r) then execute format('revoke all on table public.%I from %I',t,r); end if;
   end loop;
 end loop;
end $$;
