# Textos dos termos (cards 656 e 659)

Textos do jurídico (v1.4 do pacote) ajustados às decisões do dono: fim da perda do crédito retido e sem correção
monetária ou juros. Os textos do card 659 (intermediadores de pagamento) são **rascunhos para o jurídico/advogado
revisar**. Estes arquivos **não são publicados pelo deploy**; não há migração.

| Arquivo | Uso |
|---|---|
| `streamer-1.6.md` | Corpo inteiro dos Termos do Streamer (`streamer_terms`), minuta 1.6. No sistema, publicar como **1.7** ou o próximo número livre: a 1.6 já existe, com o texto antigo da ausência. |
| `proprietario-2.5-clausula-repasse.md` | Substitui a cláusula de repasse do corpo vigente do Termo do Proprietário (2.4), gerando a 2.5 (`owner_terms`). |
| `termos-2.1-clausula-pagamento.md` | Rascunho: substitui a cláusula 4 dos Termos de Uso 2.0 (`terms`). |
| `cancelamento-2.1-devolucao.md` | Rascunho: substitui a cláusula 6 da Política de Cancelamento 2.0 (`cancellation`). |
| `privacidade-1.4-pagamentos.md` | Rascunho: trechos das seções 2, 4, 5 e 6 e cláusula de operadores da Política de Privacidade 1.3 (`privacy`). |

## Antes de publicar

- Cada documento sai em **uma versão só**, juntando os cards que mexem nele (654 a 659), depois do card 658 e da
  revisão do advogado.
- Resolver todos os itens `[CONFIRMAR: ...]`.
- Na mesma versão da Política de Cancelamento, retirar "monetariamente atualizados" da cláusula 2 (não há correção
  nem juros; o advogado avalia) e juntar os prazos e faixas do card 654.
- A identificação da empresa, o encarregado e as parcelas vêm dos Parâmetros pelos marcadores `{...}`: conferir os
  Parâmetros antes (sem os dados obrigatórios do fornecedor o sistema recusa publicar). Não escrever CPF nem endereço
  nestes arquivos: o repositório é público.
- Conferir as promessas que o sistema ainda não cumpre (ver o PR do card 656).

## Publicação (superadministrador, um documento por vez)

Publicar pela tela de documentos, com vigência imediata e motivo. O novo aceite continua sendo exigido. Não alterar
os marcadores `{...}`: o sistema depende deles e da frase "após o aceite deste termo" para registrar o prazo de
repasse de cada venda.
