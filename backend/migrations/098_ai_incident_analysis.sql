-- 098 — MEL-0122: análise de incidente pela IA, guardada como sugestão (a IA não executa nada).
alter table public.ai_suggestions add column if not exists incident_id uuid references public.service_incidents(id) on delete cascade;
alter table public.ai_suggestions drop constraint if exists ai_suggestions_kind_check;
alter table public.ai_suggestions add constraint ai_suggestions_kind_check
  check (kind in ('ticket_draft', 'console_review', 'auto_reply', 'incident_analysis'));
create index if not exists ai_suggestions_incident_idx on public.ai_suggestions(incident_id, created_at desc);
