# 140: reversão, dívida e compensação no Stripe (teste)

Cria `stripe_recoveries` e `stripe_debt_offsets`, acrescenta `stripe_transfers.offset_cents` (zero nas linhas atuais)
e inclui o estado `offset`. Requer a 137, a 138 e a 139.

Aplicar **antes** de reiniciar a API com este código. Produção: somente pelo worker de reinício, com 0 sessões,
reservas e fila.

Reversão: voltar o código; as tabelas e a coluna podem ficar.
