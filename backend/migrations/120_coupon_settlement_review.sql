set local lock_timeout = '3s';
-- Justificativa para apurações mantidas em revisão operacional.
alter table public.owner_settlements add column if not exists hold_reason text;
