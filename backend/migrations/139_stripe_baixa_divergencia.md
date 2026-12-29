# 139: baixa de transferência divergente (Stripe, teste)

Acrescenta três colunas vazias em `stripe_divergences`. Requer a 137 e a 138.

Aplicar **antes** de reiniciar a API com este código. Produção: somente pelo worker de reinício, com 0 sessões,
reservas e fila.

Reversão: voltar o código; as colunas podem ficar.
