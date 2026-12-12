set local lock_timeout = '3s';
-- MEL-0133 A3: retry schedule and short claims, never network under a row lock.
alter table public.spectator_revocations
    add column attempts integer not null default 0 check (attempts>=0),
    add column next_attempt_at timestamptz not null default '-infinity';
create index spectator_revocations_due on public.spectator_revocations(next_attempt_at,created_at,grant_id)
    where delivered_at is null;
