# 131: preparo inerte não derruba o espectador (card 581)

- Troca apenas o gatilho `spectator_preparation_changed` em `console_preparations`, que passa a usar
  a função `spectator_preparation_authority_changed`. Não altera dados nem tabelas.
- Aplicar o arquivo inteiro em uma única transação (`set local lock_timeout='3s'`). Sem sessões, reservas
  ou fila ativas. Se falhar por `lock_timeout`, repetir. Reaplicar é seguro (`create or replace`).
- Exige PostgreSQL 14 ou mais novo (`create or replace trigger`).
- Ordem: aplicar antes ou depois do backend. O backend novo sem a migração mantém a revogação antiga.

## Desfazer

Em uma nova migração, em uma transação:

```sql
create or replace trigger spectator_preparation_changed before insert or update on public.console_preparations
for each row execute function public.spectator_authority_changed();
drop function public.spectator_preparation_authority_changed();
```
