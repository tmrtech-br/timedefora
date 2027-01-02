# Card 661 pacote 1: descontos no repasse

Cria `payout_discounts` e `payout_discount_events` (histórico somente-inserção), ambas com RLS e sem acesso para `anon` e `authenticated`. Acrescenta `discount_cents` a `owner_payouts` e `streamer_payouts` e passa a aceitar repasse de valor zero apenas quando há desconto. Nenhum dado existente é alterado: descontos antigos não entram.

Aplicar só com autorização operacional, pelo coordenador. `lock_timeout` de 3 s: se houver contenção, a migração falha inteira e pode ser repetida. Aplicar antes de subir o código que usa as colunas novas.

## Reversão

Segura apenas enquanto não houver desconto registrado; a conferência é feita dentro da própria transação, com a tabela travada. Voltar primeiro o código e então:

```sql
begin;
set local lock_timeout = '3s';
lock table public.payout_discounts in access exclusive mode;
do $$ begin
  if exists (select 1 from public.payout_discounts) then
    raise exception 'há descontos registrados: não reverter o esquema';
  end if;
end $$;
drop table public.payout_discount_events;
drop table public.payout_discounts;
drop function public.payout_discount_events_immutable();
drop function public.payout_discounts_protect();
alter table public.owner_payouts drop constraint owner_payouts_amount_cents_check;
alter table public.owner_payouts add constraint owner_payouts_amount_cents_check check (amount_cents > 0);
alter table public.owner_payouts drop column discount_cents;
alter table public.streamer_payouts drop constraint streamer_payouts_amount_cents_check;
alter table public.streamer_payouts add constraint streamer_payouts_amount_cents_check check (amount_cents > 0);
alter table public.streamer_payouts drop column discount_cents;
delete from public.schema_migrations where version = '157_card661_descontos_repasse.sql';
commit;
```

Com descontos registrados, não apagar: são histórico financeiro. Reverter só o código e corrigir por nova migração. Atenção: sem o código, o que estiver retido deixa de ser devolvido e precisa ser acertado à mão.

## Limites aceitos

- O histórico bloqueia `update` e `delete`, mas não `truncate` (mesmo padrão das demais tabelas de histórico); o acesso é só do dono do esquema.
- O motivo e o texto da decisão são texto livre da equipe e permanecem como registro financeiro após a exclusão da conta.
- Valor retido a devolver só volta em um próximo repasse; enquanto houver, a exclusão de conta fica bloqueada e o acerto sem nova venda é manual.
