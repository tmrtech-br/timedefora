# Card 664 — registros próprios (migração 156)

Aditiva. Cria `psn_account_disable_proofs`, `reservation_purchase_facts`, `streamer_release_proofs`, a coluna `stripe_accounts.activated_at`, os gatilhos de gravação, um gatilho que recusa alterar os registros gravados uma única vez, e preenche o histórico a partir de `audit_logs`. Não muda a classificação de prazos nem liga a limpeza da auditoria, que continua desligada.

## Publicação

- Só com autorização operacional, backup e nenhuma sessão em andamento. A migração vem **antes** da API: o código novo lê as tabelas e a coluna novas.
- A API anterior continua funcionando com a migração aplicada, e os gatilhos já gravam os registros dela.
- O `alter table` em `stripe_accounts` segura trava exclusiva nessa tabela até o fim do preenchimento: **as leituras dela também esperam**. Em contas PSN, reservas, streamers e na auditoria, as escritas esperam.
- `lock_timeout` de 5 s limita só a espera pela trava, não a duração do preenchimento. Se não conseguir a trava, a transação inteira é desfeita e pode ser repetida.
- Os gatilhos localizam a linha de origem comparando o id como texto, sem índice. As tabelas envolvidas são pequenas; revisar se crescerem muito.

## Conferência depois de aplicar

```sql
select count(*) from public.psn_account_disable_proofs;
select count(*) from public.reservation_purchase_facts;
select count(*) from public.streamer_release_proofs;
select count(*) from public.stripe_accounts where activated_at is not null;
```

## Reversão

1. **Voltar o código primeiro.** A versão anterior ignora as tabelas e a coluna, e os gatilhos podem continuar ativos.
2. Só depois, e apenas se um gatilho atrapalhar alguma gravação, removê-lo:

```sql
drop trigger if exists card664_record_event on public.audit_logs;
drop trigger if exists card664_record_purchase on public.reservations;
```

Não manter o código novo no ar sem os gatilhos: ele deixa de receber registros novos.

Antes de republicar o código novo, nesta ordem:

1. Recriar os dois gatilhos (as funções continuam no banco):

```sql
create trigger card664_record_event after insert on public.audit_logs
  for each row when (new.action in ('psn.account_disable_requested', 'streamer.account_released',
                                    'payment.stripe_status_changed'))
  execute function public.card664_record_event();
create trigger card664_record_purchase after insert or update on public.reservations
  for each row when (new.status = 'confirmed')
  execute function public.card664_record_purchase();
```

2. Repetir o trecho entre `backfill:begin` e `backfill:end` da migração. Ele atualiza registros mais antigos que a auditoria.

Fazer isso antes que a auditoria do período vença. Não apagar as tabelas depois que a limpeza da auditoria for ligada: elas passam a ser a única fonte.
