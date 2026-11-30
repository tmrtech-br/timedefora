alter table public.refunds add column incident_id uuid references public.service_incidents(id);
create unique index refunds_incident_idx on public.refunds (incident_id)
    where incident_id is not null and status <> 'failed';
