-- Card 597 (pacote 1): cobranças do Stripe em modo de teste.
-- A 134 é a do multiplayer (PR 850); o executor aplica as pendentes por nome, sem exigir sequência.
alter table public.payments drop constraint if exists payments_provider_check;
alter table public.payments add constraint payments_provider_check
    check (provider in ('mercadopago', 'simulated', 'stripe'));
