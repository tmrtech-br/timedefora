alter table public.oauth_states add column if not exists session_id uuid references public.auth_sessions(id) on delete set null;
