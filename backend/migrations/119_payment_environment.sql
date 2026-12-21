set local lock_timeout = '3s';
-- Ambiente declarado na preferência e confirmado na consulta do pagamento.
alter table public.payments add column if not exists provider_environment text;
alter table public.payments add column if not exists last_reconciled_at timestamptz;
do $$ begin
    if not exists (select 1 from pg_constraint where conrelid='public.payments'::regclass and conname='payments_provider_environment_check') then
        alter table public.payments add constraint payments_provider_environment_check
            check (provider_environment is null or provider_environment in ('test', 'live')) not valid;
    end if;
end $$;
alter table public.payments validate constraint payments_provider_environment_check;
-- Reversão autorizada separadamente: remover constraint e ambas as colunas.
