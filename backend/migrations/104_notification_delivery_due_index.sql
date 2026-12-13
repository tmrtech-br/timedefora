-- Card #315 / AUD-0031: cobre claim e recuperação de leases sending vencidos.
-- Runner transacional: CREATE INDEX CONCURRENTLY não é permitido aqui.
-- SHARE lock bloqueia escritas durante a construção; procedimento e rollback:
-- backend/docs/CARD315_MIGRATIONS.md. Preserva deliveries_pending_idx.
set local lock_timeout = '2s';
set local statement_timeout = '30s';

create index if not exists deliveries_due_idx
    on public.notification_deliveries (next_attempt_at)
    where status in ('pending', 'failed', 'sending');
