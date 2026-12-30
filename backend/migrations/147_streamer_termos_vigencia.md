# 147: vigência agendada dos Termos do Streamer (card 604)

Autorizada pelo dono para este card, após as revisões A e B.

## O que faz

- `policy_documents`: `scheduled_for`, `announced_at`, `immediate_reason`, `frozen_retention_days`; no máximo uma versão agendada.
- `streamer_terms_notices`: quem foi avisado de cada versão.

Não altera a versão vigente nem nenhum aceite.

## Antes de aplicar

Aplicar **antes** de publicar a API e o worker novos: o código lê as colunas novas.

## Voltar atrás

O código anterior ignora as colunas e a tabela. Uma versão agendada deixa de entrar em vigor sozinha (fica como não vigente).
