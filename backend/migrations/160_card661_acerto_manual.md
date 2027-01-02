# Card 661 pacote 2: comprovante da devolução manual

Acrescenta `manual_reason` e `manual_proof` a `payout_discount_events` (histórico somente-inserção, sem expiração). Nenhum dado existente é alterado.

Aplicar só com autorização operacional, pelo coordenador, com backup e guarda, antes de subir o código. `lock_timeout` de 3 s: se houver contenção, a migração falha inteira e pode ser repetida. A 159 pertence ao card 673; as duas são independentes.

## Reversão

Segura apenas enquanto não houver devolução manual registrada. Voltar primeiro o código e então:

```sql
begin;
set local lock_timeout = '3s';
lock table public.payout_discount_events in access exclusive mode;
do $$ begin
  if exists (select 1 from public.payout_discount_events where manual_proof is not null) then
    raise exception 'há devoluções manuais registradas: não reverter o esquema';
  end if;
end $$;
drop index public.payout_discount_events_proof_idx;
alter table public.payout_discount_events drop constraint payout_discount_events_manual_check;
alter table public.payout_discount_events drop column manual_reason, drop column manual_proof;
delete from public.schema_migrations where version = '160_card661_acerto_manual.sql';
commit;
```
