-- A classificação financeira deve sobreviver à retenção dos logs de auditoria.
alter table public.payments add column if not exists is_duplicate boolean not null default false;

-- Recupera apenas casos comprovados pelo evento de detecção; não infere os demais.
update public.payments p set is_duplicate = true
where not p.is_duplicate and exists (
    select 1 from public.audit_logs a
    where a.source = 'app' and a.action = 'payment.duplicate_approved'
      and a.table_name = 'payments' and a.record_id = p.id::text
);
