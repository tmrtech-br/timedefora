# Card 426 — registros de acesso por 6 meses

A migration 114 cria `access_records` (conta, IP, data/hora e origem), preenchida
por triggers em `auth_sessions` (login), `session_connections` (início e fim da
transmissão) e `audit_logs` (atividade autenticada, um registro por conta, IP e
minuto). Faz uma carga inicial do que ainda existe dentro do prazo.

- A exclusão de conta continua limpando IP e navegador das sessões; o registro
  separado permanece até completar 6 meses.
- A retenção da auditoria (migration 110) não afeta essa tabela.
- Não há rota de API nem exibição ao titular ou à equipe. A consulta é feita no
  banco pelo proprietário, para atender ordem judicial. Após a exclusão, o
  registro aponta apenas para o identificador interno da conta.
- O worker chama `access_records_purge()` a cada ciclo (até 5000 linhas).

## Pendência para o owner decidir

A exportação de dados do titular (`GET /me/export`) não inclui `access_records`.

## Passos do owner

1. Aplicar a migration 114 (com autorização), de preferência em horário calmo:
   a carga inicial lê `audit_logs` e segura escritas nas tabelas até o commit.
2. Publicar/reiniciar a API e o worker sem sessões ativas.
3. Se `DATABASE_URL` usar um papel que não é o dono das tabelas, conceder a ele
   `EXECUTE` em `public.access_records_purge()`.

Esta entrega não liga a retenção da auditoria (migration 110). O índice
`audit_logs_retention_idx`, `audit_retention_config.enabled` e
`AUDIT_RETENTION_ENABLED` seguem como passos separados, descritos em
`110_audit_retention.md`.
