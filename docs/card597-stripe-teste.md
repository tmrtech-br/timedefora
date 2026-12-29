# Card 597: Stripe em modo de teste (pacote 1)

Pix pelo Checkout do Stripe, com confirmação automática. **Somente teste**: chave `sk_live_` é ignorada e objeto
`livemode` é recusado. Desligado por padrão.

## Para quem vale

Só paga pelo Stripe quem cumpre tudo isto; os demais continuam exatamente como hoje:

1. Parâmetros > Pagamentos e recebimentos > Provedor de pagamento = **Stripe (somente teste)** (superadministrador);
2. "Pagamentos reais" desligado (o sistema recusa ligar os dois);
3. usuário listado em `STRIPE_TEST_USER_IDS`;
4. `STRIPE_SECRET_KEY` (`sk_test_`) e `STRIPE_WEBHOOK_SECRET` (`whsec_`) no servidor. Faltando um, a lista de teste
   recebe "pagamentos indisponíveis" (nunca cai no simulado nem cobra de outro jeito).

Uma reserva paga no teste **fica confirmada de verdade** e usa o console, sem entrar dinheiro (como o simulado de hoje).

## Preparação (quem publica)

1. Migração `135_stripe_pagamentos.sql`, pelo worker de reinício (0 sessões, reservas e fila).
2. No painel do Stripe **em modo de teste**, criar o webhook `https://<API pública>/webhooks/stripe` com os eventos:
   `checkout.session.completed`, `checkout.session.async_payment_succeeded`,
   `checkout.session.async_payment_failed`, `checkout.session.expired`, `payment_intent.succeeded`,
   `payment_intent.payment_failed`.
3. Gravar as três variáveis no ambiente da API (nunca em chat, log ou commit) e reiniciar pelo worker.
4. Conferir em Configurações > Marca (Stripe) o logo e as cores; o nome "Time de Fora" já vai na sessão.

## Roteiro do dono

| # | Fazer | Esperado |
|---|---|---|
| 1 | Sem mudar o provedor, reservar e pagar | Igual a hoje |
| 2 | Parâmetros: escolher Stripe | Mercado Pago fica desmarcado; aviso "configurado em teste" |
| 3 | Com o usuário da lista, reservar e tocar em pagar | Abre a página do Stripe, só Pix, nome Time de Fora |
| 4 | Preencher e-mail/CPF de teste, "Simular digitalização", "Authorize test payment" | Volta ao site; reserva confirmada sozinha |
| 5 | Nova reserva, abrir o Stripe e **não** pagar | Passado o prazo, a reserva expira e a sessão do Stripe é encerrada em até 2 min |
| 6 | Cancelar a reserva paga do passo 4 dentro da regra de reembolso | Estorno aparece no painel de teste do Stripe (custo real seria R$ 0,40) |
| 7 | Com usuário fora da lista, reservar | Igual a hoje |
| 8 | Voltar o provedor para Mercado Pago | Tudo como antes |

## O que acontece sozinho

- Webhook assinado e sem repetição; o estado é sempre relido no Stripe.
- A cada ciclo do worker: cobrança sem aviso há mais de 2 min é consultada.
- Uma vez por dia: conciliação Stripe x banco dos últimos dias. Divergência gera aviso à equipe e registro
  `payment.stripe_divergence`.

## Decisões pendentes do dono

1. Dia do repasse semanal (proposta: segunda-feira às 10h, America/Sao_Paulo), para o pacote 4.
2. Troca do provedor exige superadministrador. Se "só admin" incluir o administrador comum, ajustar.
3. Para vender de verdade pelo Stripe falta um pacote próprio (chave live, ativação da conta, prazos e tarifas das
   perguntas em `perguntas-stripe-vendas.md`). Hoje o código recusa.
4. Mensagens internas de estorno ainda citam "Mercado Pago", inclusive para estorno do Stripe.

## Limites conhecidos

- Não testado: pagamento completo ponta a ponta com o webhook real (depende de endereço público) e encerramento de
  sessão depois de o QR Code já ter sido gerado.
- O Stripe conta a validade do Pix a partir da geração do QR Code, então um código gerado no fim do prazo ainda
  pode ser pago depois. **Pix pago após o prazo da reserva é estornado sem confirmar**, mesmo com o horário livre
  (só no Stripe; a regra do Mercado Pago não mudou). Pagamento no prazo com aviso atrasado confirma normalmente.
- Estorno: antes de criar, o sistema procura no Stripe um estorno com a mesma chave do pedido, para não duplicar
  depois das 24 h em que o Stripe guarda a idempotência. No pacote 5: guardar o id do estorno Stripe e tratar
  `charge.refunded` e estornos feitos pelo painel.
- Conciliação roda em thread própria: até 10 cobranças por ciclo e, uma vez por dia, até 1000 lançamentos.
- Antes de qualquer chave live: conferir `metadata.origin` também no webhook e exigir MFA e motivo na troca de
  provedor.
