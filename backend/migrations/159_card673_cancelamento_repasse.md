# Card 673: preparação de apurações para cancelamentos tardios

Esta migração prepara a origem e a data de referência nas apurações existentes e
permite que não haja sessão. Não cria apurações, não altera valores existentes e
não ativa a nova regra. As linhas anteriores conservam `origin = 'session'`.
O valor retido gravado em `cancellation_requests` permanece nulo no histórico.

O pacote seguinte deve calcular os valores, definir o marco de ativação e tratar
revisões e estornos posteriores antes de criar apurações `late_cancel`.

Para voltar ao código anterior, primeiro confirme que não existem linhas com
`origin = 'late_cancel'` nem valores de `retained_cents`; se existirem, suspenda
o retorno e trate essas linhas manualmente, sem apagá-las. A retirada das colunas
e a restauração de `session_id not null` exigem migração revisada e autorização
operacional separada.
