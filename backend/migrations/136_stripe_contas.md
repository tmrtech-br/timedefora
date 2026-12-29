# 136: contas conectadas do Stripe (teste)

Cria `stripe_accounts`, vazia. Não altera dados.

Aplicar **antes** de reiniciar a API com este código, com qualquer provedor: a exclusão de conta, a exportação de
dados, o worker e a lista do Financeiro consultam a tabela mesmo com o Mercado Pago selecionado. Produção: somente
pelo worker de reinício, com 0 sessões, reservas e fila.

Reversão: voltar o código e depois `drop table public.stripe_accounts;` (as contas continuam no Stripe de teste).
