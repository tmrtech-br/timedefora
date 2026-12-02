-- M-004: Diagnóstico durante a sessão, contexto técnico e anexos privados de suporte.

alter table public.support_tickets
    add column if not exists technical_context jsonb,
    add column if not exists closed_at timestamptz;

update public.support_tickets
   set closed_at = updated_at
 where status = 'closed'
   and closed_at is null;

create table if not exists public.support_attachments (
    id uuid primary key default gen_random_uuid(),
    ticket_id uuid not null references public.support_tickets(id) on delete cascade,
    message_id uuid references public.support_messages(id) on delete set null,
    user_id uuid not null references public.users(id) on delete cascade,
    storage_key text not null,
    mime_type text not null check (mime_type in ('image/png', 'image/jpeg', 'image/webp')),
    size_bytes integer not null check (size_bytes > 0 and size_bytes <= 1048576),
    sha256 text not null,
    created_at timestamptz not null default now(),
    purged_at timestamptz
);

create index if not exists idx_support_attachments_ticket on public.support_attachments(ticket_id);
create index if not exists idx_support_attachments_user on public.support_attachments(user_id);
create index if not exists idx_support_attachments_purge on public.support_attachments(purged_at) where purged_at is null;

alter table public.support_attachments enable row level security;
drop trigger if exists support_attachments_audit on public.support_attachments;
create trigger support_attachments_audit after insert or update or delete on public.support_attachments
  for each row execute function public.audit_row_change();
do $$ begin
  if exists (select 1 from pg_roles where rolname='anon') then
    revoke all on public.support_attachments from anon;
  end if;
  if exists (select 1 from pg_roles where rolname='authenticated') then
    revoke all on public.support_attachments from authenticated;
  end if;
end $$;
