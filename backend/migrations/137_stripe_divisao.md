# 137: divisão e transferências do Stripe (teste)

Cria `stripe_splits` e `stripe_transfers`, vazias. Não altera dados.

Aplicar **antes** de reiniciar a API com este código: o worker, a lista do Financeiro e a exportação de dados
consultam as tabelas. Produção: somente pelo worker de reinício, com 0 sessões, reservas e fila.

Reversão: voltar o código e depois `drop table public.stripe_transfers, public.stripe_splits;` (transferências já
criadas continuam no Stripe de teste).
