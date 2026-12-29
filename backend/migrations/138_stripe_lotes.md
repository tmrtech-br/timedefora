# 138: repasse semanal do Stripe (teste)

Cria `stripe_batches`, `stripe_batch_items` e `stripe_divergences` e acrescenta três colunas em `stripe_transfers`
(vazias). Requer a 137 aplicada antes.

Aplicar **antes** de reiniciar a API com este código. Produção: somente pelo worker de reinício, com 0 sessões,
reservas e fila.

Reversão: voltar o código; as tabelas novas podem ficar ou ser removidas depois.
