# Extrato e dados do cadastro Stripe de teste (card 597, pacote 7)

Tudo é filtrado no servidor pelo usuário da sessão e exige a mesma habilitação do cadastro Stripe de teste (provedor Stripe, chave de teste, webhook e lista de teste). Equipe precisa também do Financeiro e MFA. A lista global de vendas do relatório do lote nunca é entregue.

## Extrato (`GET /me/stripe-statement`)

- Lote com fotografia (`stripe_batches.report`, migração 141): mostra a entrada da pessoa como foi registrada no fechamento.
- Lote sem fotografia (anterior à 141): calculado na hora por `stripe_payouts._summary`, a mesma regra da fotografia, e marcado como calculado. Só entram os lotes em que a pessoa tem envio ou venda que não saiu (uma consulta), no máximo os 8 mais novos.
- Venda que falhou nas 3 tentativas entra como retida, com o motivo "Não foi possível enviar neste repasse; entra no próximo." (também no resumo por e-mail e no relatório dos superadministradores).
- Um valor retido volta a aparecer nos lotes seguintes até ser enviado: os retidos não se somam.
- Transferências e reversões/dívidas próprias vêm do banco; o saldo da dívida é o atual.
- Limites: 52 lotes, 100 transferências e 100 devoluções mais recentes; a tela avisa quando corta. 30 pedidos a cada 10 min. Envio de lote ainda aberto aparece como "repasse em andamento". Nenhuma chamada ao Stripe. A migração 141 não é aplicada por esta mudança.

## Dados do cadastro (`GET /me/stripe-account/details`)

Lidos na hora no Stripe de teste (conta v2 e contas bancárias v1), sem gravar nada: nome, e-mail mascarado, situação, data de criação da conta, data de ativação (última passagem para "ativo" na trilha de auditoria; sem registro, fica de fora), banco e quatro finais, próximo repasse pela mesma regra do envio. Nunca CPF, conta completa, agência ou IDs do Stripe. Cada leitura espera no máximo 6 s e, se a primeira estourar, a segunda é pulada. Falha passageira devolve o que houver com `stripe_failed`; recusa definitiva na leitura do banco só deixa o banco de fora.

## Volta do Stripe (`?retorno=1`)

A tela mostra "Confirmando seu cadastro no Stripe..." com o selo neutro e consulta a situação até 8 vezes. O prazo total é de 50 s e cada consulta espera no máximo 12 s. Ao terminar (ativo, sem ativar, sem resposta ou limite atingido) o `?retorno=1` sai do endereço; sem ativar, fica o aviso e o botão "Atualizar situação". Um 429 encerra na hora e pede para aguardar.
