# Extrato e dados do cadastro Stripe de teste (card 597, pacote 7)

Tudo é filtrado no servidor pelo usuário da sessão e exige a mesma habilitação do cadastro Stripe de teste (provedor Stripe, chave de teste, webhook e lista de teste). Equipe precisa também do Financeiro e MFA. A lista global de vendas do relatório do lote nunca é entregue.

## Extrato (`GET /me/stripe-statement`)

- Lote com fotografia (`stripe_batches.report`, migração 141): mostra a entrada da pessoa como foi registrada no fechamento.
- Lote sem fotografia (anterior à 141): calculado na hora por `stripe_payouts._summary`, a mesma regra da fotografia, e marcado como calculado. O enviado não muda; o retido mostra só o que continua retido.
- Um valor retido volta a aparecer nos lotes seguintes até ser enviado: os retidos não se somam.
- Transferências e reversões/dívidas próprias vêm do banco; o saldo da dívida é o atual.
- Limites: 52 lotes e 100 transferências mais recentes. Nenhuma chamada ao Stripe. A migração 141 não é aplicada por esta mudança.

## Dados do cadastro (`GET /me/stripe-account/details`)

Lidos na hora no Stripe de teste (conta v2 e contas bancárias v1), sem gravar nada: nome, e-mail mascarado, situação, data de criação da conta, banco e quatro finais, próximo repasse previsto pela agenda semanal. Nunca CPF, conta completa, agência ou IDs do Stripe. Falha do Stripe devolve o que houver com `stripe_failed`.

Não é exibida a data de ativação: não é guardada e o Stripe não a informa.

## Volta do Stripe (`?retorno=1`)

O cartão mostra "Confirmando seu cadastro no Stripe..." com o selo neutro e consulta a situação 8 vezes em 45 s (abaixo do limite de 12 a cada 10 min). Ao ativar, avisa. Sem ativar, para e informa que pode levar alguns minutos, com o botão "Atualizar situação". Um 429 encerra as consultas na hora.
