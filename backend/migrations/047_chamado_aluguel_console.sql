-- Categoria "aluguel de console" nos chamados de suporte.
alter table public.support_tickets drop constraint if exists support_tickets_category_check;
alter table public.support_tickets add constraint support_tickets_category_check
  check (category in ('geral','pagamento','sessao','conta','reembolso','tecnico','aluguel'));
