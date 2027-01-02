# Card 664 — registros próprios (migração 156)

Aditiva. Cria `psn_account_disable_proofs`, `reservation_purchase_facts`, `streamer_release_proofs`, a coluna `stripe_accounts.activated_at`, dois gatilhos e preenche o histórico a partir de `audit_logs`. Não muda a classificação de prazos nem liga a limpeza da auditoria, que continua desligada.

## Publicação

- Só com autorização operacional, backup e nenhuma sessão em andamento. A migração vem **antes** da API: o código novo lê as tabelas e a coluna novas.
- A API anterior continua funcionando com a migração aplicada, e os gatilhos já gravam os registros dela.
- Durante a migração, escritas em contas PSN, reservas, streamers, cadastros Stripe e na auditoria esperam o preenchimento terminar. `lock_timeout` de 5 s: se não conseguir a trava, a transação inteira é desfeita e pode ser repetida.

## Conferência depois de aplicar

```sql
select count(*) from public.psn_account_disable_proofs;
select count(*) from public.reservation_purchase_facts;
select count(*) from public.streamer_release_proofs;
select count(*) from public.stripe_accounts where activated_at is not null;
```

## Reversão

Voltar o código é suficiente: a versão anterior ignora as tabelas e a coluna. Se um gatilho atrapalhar alguma gravação, removê-lo:

```sql
drop trigger if exists card664_record_event on public.audit_logs;
drop trigger if exists card664_record_purchase on public.reservations;
```

Sem os gatilhos, o código novo não recebe registros novos: repetir o trecho entre `backfill:begin` e `backfill:end` da migração antes de republicá-lo. Não apagar as tabelas depois que a limpeza da auditoria for ligada: elas passam a ser a única fonte.
