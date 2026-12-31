# 151: valor retido (card 656, pacote 2)

Não aplicada em nenhum banco real. Aplicar **antes** de publicar a API com este código, depois do ok do dono.

- `retained_values`: início do prazo de cada valor parado por falta de dados de recebimento e data dos avisos de
  30, 180 e 335 dias. Tabela nova e vazia; nenhuma linha existente muda.
- A contagem começa na primeira vez em que o sistema encontra o valor parado (nunca retroage).

## Voltar atrás
O código anterior ignora a tabela; ela pode ficar. Apagá-la perde o registro dos avisos já enviados.
