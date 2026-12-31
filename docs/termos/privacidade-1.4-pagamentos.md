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


## Rascunho complementar — dados do pagador (não publicado)

Ao pagar uma reserva, tratamos os dados necessários para identificar a transação e acompanhar seu valor, meio, situação, confirmação, devoluções e contestações. Conforme o meio e o provedor, podem ser necessários nome, e-mail e informações de pagamento; confirmar os campos efetivamente coletados em cada fluxo antes da publicação. Não armazenamos dados completos de cartão.

O provedor aplicável recebe os dados necessários ao processamento e pode tratá-los para segurança, prevenção a fraudes e cumprimento de obrigações legais. Quando utilizado, o Stripe trata os dados conforme sua [Política de Privacidade](https://stripe.com/br/privacy); suas funções de controlador ou operador dependem da atividade. A transferência internacional, quando aplicável, deve observar as salvaguardas legais. [CONFIRMAR: entidade contratada, países, salvaguardas e fluxos reais de coleta.]

Os dados são conservados pelo tempo necessário às finalidades e às obrigações aplicáveis; [CONFIRMAR: prazos por categoria e canal do controlador]. O titular pode solicitar ao controlador confirmação, acesso, correção e os demais direitos previstos na LGPD, observadas as condições legais. Consulte também a [ANPD](https://www.gov.br/anpd/pt-br/assuntos/titular-de-dados). Revisão jurídica e validação operacional são necessárias antes da publicação.
