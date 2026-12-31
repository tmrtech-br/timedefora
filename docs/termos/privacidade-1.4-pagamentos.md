## 2. Dados tratados

Substituir a frase sobre o intermediador de pagamentos por:

Recebemos do intermediador de pagamentos informações de valor, meio de pagamento, situação e identificadores da transação (não armazenamos dados completos de cartão).

Acrescentar:

Para proprietários e streamers que fazem o cadastro de recebimento no Stripe, enviamos ao Stripe nome, sobrenome, e-mail e um identificador interno da conta, e guardamos o identificador e a situação do cadastro. CPF, dados bancários, imagem e demais informações de verificação são informados diretamente ao Stripe; o portal pode exibir dados resumidos da conta bancária informados por ele.

## 4. Compartilhamento, fornecedores e inteligência artificial

Substituir a linha de pagamentos por:

- Pagamentos e devoluções: Mercado Pago (MercadoPago.com Representações Ltda. / Grupo Mercado Livre);
- Cadastro de recebimento, pagamentos e transferências: Stripe [CONFIRMAR: razão social do contratado], em ambiente de teste até a conclusão dos testes e, se aprovado, em operação real;

## 5. Transferências internacionais

No item "Estados Unidos e rede global de infraestrutura/borda", acrescentar:

Stripe, para cadastro de recebimento, pagamentos e transferências [CONFIRMAR: países de tratamento e salvaguarda contratual];

## 6. Retenção, expiração e eliminação

Acrescentar à tabela:

| Categoria de dados | Prazo de retenção e mecanismo de expiração | Comportamento na exclusão de conta |
|---|---|---|
| Vínculo com o cadastro de recebimento no Stripe (identificador e situação da conta) | Enquanto a conta estiver ativa; depois, o identificador segue o prazo dos registros de auditoria | O vínculo é removido; o identificador permanece em registro restrito para que a equipe encerre a conta no Stripe [CONFIRMAR: prazo do encerramento]. O Stripe pode conservar dados conforme as obrigações legais dele |

## Operadores de pagamento (substitui a cláusula C do texto do jurídico)

Os dados de pagamento são tratados pelos intermediadores Mercado Pago e Stripe, cada um como operador ou controlador independente conforme a sua função, com transferência internacional quando aplicável. Enquanto o Stripe estiver em ambiente de teste, nenhum dinheiro é movimentado por ele, mas os dados informados no cadastro de recebimento (como nome, sobrenome e e-mail) são dados reais e são tratados por ele. Passando o Stripe à operação real, esta Política continua valendo e a mudança será avisada antes na Plataforma. A entrada de novo operador de pagamento será comunicada nesta Política antes do início do tratamento. Dúvidas e pedidos: {email_privacidade}.
