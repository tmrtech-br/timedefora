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
   `payment_intent.payment_failed`, `charge.dispute.created`, `charge.dispute.updated` e `charge.dispute.closed`.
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

## Pacote 2: cadastro de quem recebe

Quem é proprietário de console ou streamer (conta de proprietário ligada a ele, ou mesmo e-mail **confirmado**),
está em `STRIPE_TEST_USER_IDS` e com o Stripe escolhido vê **Completar cadastro no Stripe** em `/recebimentos` e em
Configurações de recebimento (Portal do proprietário e `/recebimentos`). Uma conta por pessoa. O link é criado na hora, só para a própria pessoa logada (vale poucos
minutos e o Stripe pede para não enviá-lo por e-mail). CPF, banco, termos e selfie são informados no Stripe.

Situação: **Pendente** (não concluiu), **Restrito** (voltou do cadastro, ou já foi ativo, e o Stripe ainda barra) e
**Ativo** (pode receber transferências). A equipe com Financeiro vê a lista em Repasses a proprietários.
Cada mudança de situação avisa a pessoa e fica na auditoria. Cadastro feito errado: o superadministrador usa
**Desvincular** (com motivo); a conta antiga continua no Stripe de teste. A exclusão de conta também desvincula
(o id fica na auditoria para encerrar a conta no Stripe).
Lembrete automático a cada 3 dias, no máximo 5, apontando para `/recebimentos`.

Preparação: migração `136_stripe_contas.sql`. Opcional: no Stripe de teste, um segundo webhook para eventos das
**contas conectadas** (`account.updated`) no mesmo endereço, com o segredo em `STRIPE_CONNECT_WEBHOOK_SECRET`.
Sem ele, o worker consulta as pendentes de hora em hora e as ativas uma vez por dia.

| # | Fazer | Esperado |
|---|---|---|
| 1 | Com um dono da lista, abrir Portal do proprietário > Configurações de recebimento | Cartão "Conta Stripe de teste" como "Pendente", ao lado do Pix; o Pix continua igual |
| 2 | Tocar em **Completar cadastro no Stripe**, digitar o código recebido por e-mail e abrir | Abre o cadastro do Stripe em modo de teste; chegam os avisos de conta criada e link gerado |
| 3 | Preencher com dados de teste e voltar ao site | "Ativo", ou "Restrito" enquanto o Stripe confere |
| 4 | Financeiro: Repasses a proprietários | Tabela "Cadastro no Stripe (teste)" com a mesma situação |
| 5 | Usuário fora da lista, ou provedor em Mercado Pago | Nada aparece |

O repasse atual por Pix **não muda** neste pacote; a retenção até a conta ficar ativa entra no pacote 4.

## Pacote 8: exigência para publicação

O parâmetro `stripe_required_to_publish` começa desligado. Só o superadministrador com MFA confirmado pode alterá-lo,
mediante motivo auditado. Quando ligado, o gateway for Stripe e o recebedor estiver na lista de teste, publicar ou
reativar exige Pix válido e conta Stripe ativa, consultada novamente no Stripe; falhas na consulta bloqueiam a operação.
Ativar ou renovar cupom com comissão também verifica o cadastro do recebedor. A chave Pix continua obrigatória.

Indisponibilidade do Stripe ou de sua configuração registra aviso e alerta aos superadministradores. A publicação e a
ativação de comissão aguardam nova consulta; para reservas e remarcações de consoles já publicados, vale o estado
local: `restricted` continua bloqueado e contas ativas, pendentes ou ainda sem vínculo não são bloqueadas pela falha.
Contas desvinculadas após restrição mantêm a restrição até um novo cadastro ser ativado.

A ativação não despublica consoles. Uma conta que se torne restrita impede novas reservas e mantém as reservas e
sessões existentes; proprietário e superadministradores recebem aviso e repasses permanecem retidos. Contas ainda
pendentes ou sem vínculo em consoles publicados antes da ativação não bloqueiam reservas apenas pela ativação.
Durante os testes a lista `STRIPE_TEST_USER_IDS` limita a exigência; **revisar e retirar essa limitação somente quando
o dono decidir sair do teste**. Não ligar o parâmetro como substituto de uma decisão de ativação em produção.

## Pacote 3: divisão por venda e transferência

Toda venda paga no Stripe com proprietário ou streamer ganha um registro da divisão: total (menos estornos),
proprietário, streamer e plataforma. Os valores são os das apurações que já existem. Quem é proprietário e streamer
recebe as duas partes numa transferência só. **Venda do Stripe nunca entra no repasse por Pix.**

Neste pacote a transferência é **manual** (superadministrador, em Repasses a proprietários); o envio semanal é o
pacote 4. Só transfere: venda aprovada há mais de 7 dias, apuração liberada, sem estorno ou contestação, pessoa na
lista de teste, **24 horas depois do fim da sessão** e conta **Ativa** (relida na hora). O superadministrador
informa o **motivo**, que vai para a auditoria. Sem isso fica **retida** e pode ser enviada depois. Repetir não
paga duas vezes: há chave única por venda e parte, chave de idempotência e conferência no Stripe pelo grupo da venda.

Proteções do dinheiro já enviado:

- Estorno ou revisão depois da transferência: a venda mostra **"Estorno após transferência: R$ X a recuperar"**,
  fica na auditoria e os superadministradores são avisados. A reversão é o pacote 5.
- Parte pendente nunca ultrapassa o que a venda ainda retém (total menos estornos menos o já enviado).
- Envio sem resposta: o worker confere no Stripe pelo grupo da venda e registra o valor real; se moeda, cobrança,
  valor ou conta não baterem, não registra, não reenvia e avisa.
- A tarifa do Stripe sai da parte da plataforma (o valor mostrado é antes da tarifa).
- Exceção de teste: com o "repasse de teste" (card 584) ligado, fora de produção, a apuração ainda aparece no fluxo
  manual de teste, sem dinheiro.

Preparação: migração `137_stripe_divisao.sql`.

| # | Fazer | Esperado |
|---|---|---|
| 1 | Com comprador, dono e streamer na lista, pagar pelo Stripe e jogar a sessão | Em até alguns minutos a venda aparece na tabela "Divisão por venda", como "Aguardando 7 dias" |
| 2 | Conferir os valores | Proprietário e streamer iguais aos das apurações; plataforma = o resto |
| 3 | Depois de 7 dias, com as contas ativas, tocar em **Transferir** e informar o motivo | "Transferido"; no painel de teste do Stripe há uma transferência por pessoa |
| 4 | Tocar de novo (ou duas pessoas ao mesmo tempo) | Nada novo no Stripe |
| 5 | Com conta não ativa | "Retido (conta ainda não está ativa)"; transferir depois de ativar |

Falta (próximos pacotes): envio semanal automático (4) e reversão quando há estorno depois de transferido (5).

## Pacote 4: repasse semanal automático

Toda **segunda às 10h (America/Sao_Paulo)** o sistema envia o que já pode sair, com as mesmas regras do botão do
pacote 3. Dia e hora ficam em Parâmetros > Pagamentos e recebimentos, só para o superadministrador, e só valem com o
Stripe selecionado. Se o servidor estiver fora na hora marcada, o lote roda **uma vez ao voltar** e os
superadministradores são avisados quando o atraso passa de 24 h; lote interrompido é retomado. Ao ligar o Stripe
ou mudar dia e hora, horário que já passou **não** dispara lote (a hora atual dispara). Há no máximo um lote por
semana; ao mudar o dia, o intervalo até o lote seguinte pode chegar a 13 dias. Salvar o mesmo valor não conta como
mudança. Cada pessoa vê no resumo só a própria parte, com o motivo do que ficou retido.

- Quem não está apto fica **retido** e entra no lote da semana seguinte.
- Falha é repetida até 3 vezes, de 10 em 10 minutos. Antes de avisar, o sistema pergunta ao Stripe: só conta como
  falha o que não saiu de fato.
- No fim do lote cada pessoa recebe um resumo: quanto saiu, em quantas vendas e quanto ficou retido.
- Transferência no Stripe que não bate com a nossa (ou repetida) é registrada como divergente: conta no teto da
  venda, nunca é refeita e gera alerta.

Preparação: migrações `137`, `138` e `139`, nesta ordem.

Divergência: depois de reverter por inteiro a transferência no painel do Stripe, o superadministrador toca em **Dar
baixa** em Repasses e informa o motivo. O sistema confere no Stripe e libera o envio correto.

| # | Fazer | Esperado |
|---|---|---|
| 1 | Parâmetros com Stripe: conferir "Repasse semanal no Stripe" | segunda, 10h; admin comum não altera |
| 2 | Com venda de mais de 7 dias, marcar o dia de hoje e a hora atual | Em poucos minutos sai o lote; a tela de Repasses mostra "Último lote semanal" |
| 3 | Conferir o e-mail de quem recebe | Resumo com o total enviado |
| 4 | Voltar para segunda, 10h | Nada é reenviado |

Falta: reversão quando há estorno depois de transferido (pacote 5).

## Pacote 5: reversão, dívida e compensação

Quando um estorno (ou revisão) deixa alguém com mais do que a venda permite, o sistema **reverte** o excesso no
Stripe sozinho. Se o Stripe recusar o pedido (conta sem saldo), o que faltar vira **dívida** de quem recebeu, abatida
das próximas transferências; o resumo do lote informa o desconto. Dívida revertida depois no painel do Stripe é
baixada sozinha. Recusa por chave ou permissão não vira dívida: avisa e tenta de novo. Não há reversão automática com
apuração em dúvida, donos diferentes, estorno em andamento ou divergência: o aviso aos superadministradores diz que a
venda ficou para revisão.

Preparação: migrações `137` a `140`, nesta ordem.

| # | Fazer | Esperado |
|---|---|---|
| 1 | Depois de transferir, estornar a venda em parte | Em poucos minutos: "Revertido R$ X" na venda; no Stripe, a reversão aparece na transferência |
| 2 | Estornar com a conta do recebedor sem saldo | "Dívida R$ X (falta abater R$ X)" e aviso aos superadministradores |
| 3 | Transferir outra venda dessa pessoa | Sai o valor menos a dívida; a dívida zera |

## Pacote 6: conciliação e relatório semanal

Somente superadministrador, em **Repasses**. "Conciliação Stripe" mostra as pendências do sistema (retidos, falhas,
dívidas, reversões, divergências, contas não ativas) e, em **Conferir no Stripe**, o saldo, os depósitos e as
diferenças entre as transferências dos últimos 30 dias e o registro. A conferência só lê; se cortar por limite, avisa
que foi parcial. Ao fechar o lote semanal, o relatório é gravado (não muda depois) e os superadministradores recebem
um aviso só com totais.

Preparação: migrações `137` a `141`, nesta ordem.

| # | Fazer | Esperado |
|---|---|---|
| 1 | Abrir Repasses e tocar em **Conferir no Stripe** | Saldo, depósitos e "Nenhuma diferença" |
| 2 | Deixar o lote semanal rodar | E-mail e sino "Relatório semanal do repasse"; botão **Ver relatório** no lote |

## Segurança de quem recebe (decisão do dono: opção mais segura)

- **Todo** link de cadastro (primeiro, refazer, conta nova, completar ou trocar banco) exige código de 8 dígitos
  enviado ao e-mail: 5 minutos, uso único, preso à pessoa, ao e-mail e a esta finalidade; 3 envios e 5 tentativas
  a cada 15 minutos. Sessão tomada sem acesso ao e-mail não gera link. Conta ativa não reabre.
- A conta não tem painel próprio no Stripe (`dashboard: none`): a mudança de banco só passa por esses links.
- Aviso imediato por e-mail e no site em: conta criada, link gerado, mudança de situação e desvínculo.
- Auditoria: `payment.stripe_account_created`, `_link_issued`, `_status_changed`, `_account_unlinked` (90 dias).
- Desvincular: só superadministrador, com motivo.

## Antes de qualquer chave live

- Antes do pacote 4: webhook reconhecido pelo sufixo da URL e as 4 BAIXAS do parecer 856 A.
- Tela de Parâmetros: o webhook é reconhecido pelo fim do endereço; comparar com o endereço público da API
  (`api_public_url`) para não aceitar o de outro ambiente.
- Pacote 4: reler a conta no Stripe antes de transferir (conta encerrada ou com erro pode constar ativa).

## Decisões

1. Repasse semanal: segunda-feira às 10h (America/Sao_Paulo), dia e hora parametrizáveis só por superadministrador
   (pacote 4). Troca de provedor: só superadministrador.
2. Para vender de verdade pelo Stripe falta um pacote próprio (chave live, ativação da conta, prazos e tarifas das
   perguntas em `perguntas-stripe-vendas.md`). Hoje o código recusa.
3. Mensagens internas de estorno ainda citam "Mercado Pago", inclusive para estorno do Stripe.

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
