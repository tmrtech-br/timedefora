-- Card 499 (PR B): e-mail do streamer, conta de proprietário dele e registro do envio de boas-vindas.
set local lock_timeout = '3s';

alter table public.streamers
  add column email text check (email is null or length(email) <= 254),
  add column owner_user_id uuid references public.users(id),
  add column email_sent_at timestamptz,
  add column email_sent_by uuid references public.users(id);
