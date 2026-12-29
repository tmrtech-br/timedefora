# 136: contas conectadas do Stripe (teste)

Cria `stripe_accounts`, vazia. Não altera dados.

Aplicar **antes** de reiniciar a API com este código se o provedor escolhido for Stripe; com Mercado Pago a tabela
não é consultada pelo pagamento. Produção: somente pelo worker de reinício, com 0 sessões, reservas e fila.

Reversão: `drop table public.stripe_accounts;` (as contas continuam existindo no Stripe de teste).
