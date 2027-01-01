# Migração 155 — obrigações de estorno

Cria vínculo imutável de obrigação, identifica tentativas legadas incertas e armazena resolução administrativa e divergência externa. Mantém o índice de incidente da migração 057 e admite parciais vinculadas pela obrigação. As novas tabelas têm RLS e não concedem acesso a `anon` ou `authenticated`.

Preparada para revisão e teste em PostgreSQL descartável; não executar em ambiente operacional sem autorização do owner e as salvaguardas de publicação. Confirmar que o número continua livre antes de aplicar.

A ação de bloqueio de entrada recebe retenção de 7 dias. A migração reconstrói o índice de retenção após alterar a função; a operação exige planejamento de janela e autorização antes de qualquer aplicação operacional.
