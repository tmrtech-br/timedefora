# 140: reversão, dívida e compensação no Stripe (teste)

Cria `stripe_recoveries` e `stripe_debt_offsets`, acrescenta `stripe_transfers.offset_cents` (zero nas linhas atuais)
e inclui o estado `offset`. Requer a 137, a 138 e a 139.

Aplicar **antes** de reiniciar a API com este código. Produção: somente pelo worker de reinício, com 0 sessões,
reservas e fila.

Voltar o código **não é seguro depois do primeiro uso**. O código anterior não conhece o estado `offset` nem as
recuperações: apagaria o abatimento, enviaria de novo a parte inteira e contaria como enviado o que foi revertido.

Antes de voltar: desligar o repasse Stripe (voltar o provedor para Mercado Pago **e** retirar a chave de teste do
ambiente, para o botão manual e o worker pararem) e conferir que estas duas consultas devolvem zero:

```sql
select count(*) from stripe_transfers where status='offset' or offset_cents > 0;
select count(*) from stripe_recoveries;
```

Se alguma devolver mais que zero, não voltar o código: corrigir adiante. As tabelas e a coluna podem ficar.
