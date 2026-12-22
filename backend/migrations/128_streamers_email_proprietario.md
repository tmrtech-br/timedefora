# Migração 128 — e-mail e conta de proprietário do streamer

Card 499 (PR B). Só acrescenta quatro colunas anuláveis em `streamers`: `email`, `owner_user_id`,
`email_sent_at` e `email_sent_by`. Não reescreve a tabela, não altera dados e não mexe na retenção da auditoria
(`streamer.%` já é de 90 dias desde a 127).

- Aplicar com `python -m app.migrate` **antes** de subir o código deste PR (depois da 127).
- Voltar atrás: o código anterior ignora as colunas; se precisar removê-las,
  `alter table public.streamers drop column email, drop column owner_user_id, drop column email_sent_at, drop column email_sent_by;`
