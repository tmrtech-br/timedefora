# Card 401 — Timeout de ociosidade em transação na role

## O que muda no banco
`ALTER ROLE <role das migrations> SET idle_in_transaction_session_timeout = 300000` (5 min).
**O ALTER ROLE vale para o cluster inteiro** (todos os bancos em que a role conecta, inclusive outros projetos/ferramentas que usem a mesma role), não só para este banco. Nenhuma tabela, índice, dado ou função é alterado. Só novas sessões da role são afetadas;
sessões abertas continuam como estão até reconectar.

## Por quê
Incidente de 18/12/2026: três conexões ficaram 11-12 min em `idle in transaction`, seguraram
locks e esgotaram o pool. A API também aplica 60 s e `lock_timeout` de 15 s por transação
(`SET LOCAL` em `tx()`); o valor da role é o piso de segurança mais frouxo, que cobre a janela
entre `BEGIN` e o primeiro SELECT e caminhos fora de `tx()`.

## Segurança operacional
- Idempotente: reexecutar apenas reafirma o valor.
- Qualquer erro do `ALTER ROLE` (`exception when others`: permissão, role gerenciada etc.) vira `NOTICE` com a mensagem e o comando manual; a migration nunca derruba o deploy.
- Transações que precisam passar de 5 min ociosas (ex.: `owner_payouts.dispatch`, que chama o provedor em loop) usam `tx(idle_timeout_ms=0)`, que sobrescreve também o valor da role.
- `lock_timeout` não é fixado na role porque migrations esperam locks legitimamente.

## Rollback
`ALTER ROLE <role> RESET idle_in_transaction_session_timeout;` (efeito em novas sessões).
Se o valor interferir em algum job, aumentar para esse job com `SET LOCAL` na transação ou
`tx(idle_timeout_ms=...)`.
