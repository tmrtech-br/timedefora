# 147: vigência agendada dos Termos do Streamer (card 604)

Autorizada pelo dono para este card, após as revisões A e B.

## O que faz

- `policy_documents`: `scheduled_for`, `announced_at`, `immediate_reason`, `frozen_retention_days`, `replaces_id`, `superseded_at`; no máximo uma versão agendada.
- `streamer_terms_notices`: quem foi avisado de cada versão.

Não altera a versão vigente nem nenhum aceite.

## Publicar Termos do Streamer por SQL

Se a vigente mudar por fora (outra migração) com uma versão agendada, a agendada é descartada (`superseded_at`) na primeira leitura ou passada do worker, sem substituir o texto publicado. Quem escrever a migração deve conferir se há agendada e avisar os vinculados.

## Antes de aplicar

Aplicar **antes** de publicar a API e o worker novos: o código lê as colunas novas.

## Voltar atrás

O código anterior ignora as colunas e a tabela. Uma versão agendada deixa de entrar em vigor sozinha (fica como não vigente).
