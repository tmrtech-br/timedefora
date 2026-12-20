-- Ambiente comprovado ao criar a preferência. Registros antigos permanecem desconhecidos.
alter table public.payments add column if not exists provider_environment text;
alter table public.payments add constraint payments_provider_environment_check
    check (provider_environment is null or provider_environment in ('test', 'live'));
