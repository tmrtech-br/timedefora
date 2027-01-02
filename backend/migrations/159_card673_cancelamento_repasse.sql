-- Card 673, pacote 1: preparar apurações sem sessão; nenhuma linha nova é criada.
set local lock_timeout = '3s';

alter table public.owner_settlements alter column session_id drop not null;
alter table public.owner_settlements add column origin text not null default 'session';
alter table public.owner_settlements add column reference_at timestamptz;
alter table public.owner_settlements add constraint owner_settlements_origin_ck
  check ((origin = 'session' and session_id is not null)
      or (origin = 'late_cancel' and reference_at is not null));

alter table public.streamer_commissions alter column session_id drop not null;
alter table public.streamer_commissions add column origin text not null default 'session';
alter table public.streamer_commissions add column reference_at timestamptz;
alter table public.streamer_commissions add constraint streamer_commissions_origin_ck
  check ((origin = 'session' and session_id is not null)
      or (origin = 'late_cancel' and reference_at is not null));

alter table public.cancellation_requests add column retained_cents integer
  check (retained_cents >= 0);
