# Card 673: preparação de apurações para cancelamentos tardios

Esta migração prepara a origem e a data de referência nas apurações existentes e
permite que não haja sessão. Não cria apurações, não altera valores existentes e
não ativa a nova regra. As linhas anteriores conservam `origin = 'session'`.
O valor retido gravado em `cancellation_requests` permanece nulo no histórico.

O pacote seguinte deve calcular os valores, definir o marco de ativação e tratar
revisões e estornos posteriores antes de criar apurações `late_cancel`.

**Ordem obrigatória de publicação:** com autorização operacional, aplicar a
migração 159 antes de disponibilizar ou reiniciar a API com o código novo. O
código novo consulta essas colunas e falha se a migração estiver pendente. O
código anterior continua compatível com o esquema já migrado.

Antes de ativar o pacote 2: proteger os recálculos `refresh` contra sobrescrever
apurações de cancelamento; implementar revisão manual e automática sem sessão;
preservar a data de corte desligada por padrão; calcular `retained_cents` e
limitar comissão ao saldo após o proprietário; tratar estornos posteriores pelas
obrigações do card 678; impedir alterações indevidas das datas e valores fixados.
A data de referência deve ser a maior entre a decisão, o fim agendado e o fim da
sessão, com teste de consistência entre Pix e Stripe quando houver sessão.

Para voltar ao código anterior, primeiro confirme que não existem linhas com
`origin = 'late_cancel'` nem valores de `retained_cents`; se existirem, suspenda
o retorno e trate essas linhas manualmente, sem apagá-las. A retirada das colunas
e a restauração de `session_id not null` exigem migração revisada e autorização
operacional separada.
