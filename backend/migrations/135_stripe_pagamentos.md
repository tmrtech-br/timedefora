# 135: cobranças do Stripe (teste)

Amplia o `check` de `payments.provider` para aceitar `stripe`. Não cria tabela nem altera dados.

Aplicar **antes** de selecionar Stripe em Parâmetros; sem a migração, só o checkout Stripe falha.
Produção: somente pelo worker de reinício, com 0 sessões, reservas e fila.

Reversão (só se não houver linha com `provider='stripe'`): recriar o `check` com `('mercadopago','simulated')`.
