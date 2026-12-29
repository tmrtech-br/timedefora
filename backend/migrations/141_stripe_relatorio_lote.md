# 141: relatório semanal do lote (teste)

Acrescenta `stripe_batches.report` (nulo nos lotes anteriores, que ficam sem relatório). Requer a 138 (e, pela ordem
de publicação, 137 a 140).

Aplicar **antes** de reiniciar a API com este código. Produção: somente pelo worker de reinício, com 0 sessões,
reservas e fila.

Reversão: voltar o código; a coluna pode ficar.
