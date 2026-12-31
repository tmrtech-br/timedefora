# Textos dos termos (card 656)

Textos do jurídico (v1.4 do pacote) ajustados às decisões do dono: fim da perda do crédito retido e sem correção
monetária ou juros. Estes arquivos **não são publicados pelo deploy**; não há migração.

| Arquivo | Uso |
|---|---|
| `streamer-1.6.md` | Corpo inteiro dos Termos do Streamer 1.6 (`streamer_terms`). |
| `proprietario-2.5-clausula-repasse.md` | Substitui a cláusula de repasse do corpo vigente do Termo do Proprietário (2.4), gerando a 2.5 (`owner_terms`). |

## Antes de publicar

- A identificação da empresa, o encarregado e as parcelas vêm dos Parâmetros pelos marcadores `{...}`: conferir os
  Parâmetros antes (sem os dados obrigatórios do fornecedor o sistema recusa publicar). Não escrever CPF nem endereço
  nestes arquivos: o repositório é público.
- Conferir as promessas que o sistema ainda não cumpre (ver o PR do card 656).

## Publicação (superadministrador, um documento por vez)

Publicar pela tela de documentos, com vigência imediata e motivo. O novo aceite continua sendo exigido. Não alterar
os marcadores `{...}`: o sistema depende deles e da frase "após o aceite deste termo" para registrar o prazo de
repasse de cada venda.
