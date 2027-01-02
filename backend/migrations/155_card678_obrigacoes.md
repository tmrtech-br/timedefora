# Migração 155 — obrigações de estorno

Cria vínculo imutável de obrigação, identifica tentativas legadas incertas e armazena resolução administrativa e divergência externa. Mantém o índice de incidente da migração 057 e admite parciais vinculadas pela obrigação. As novas tabelas têm RLS e não concedem acesso a `anon` ou `authenticated`.

Preparada para revisão e teste em PostgreSQL descartável; não executar em ambiente operacional sem autorização do owner e as salvaguardas de publicação. Confirmar que o número continua livre antes de aplicar.

A ação de bloqueio de entrada recebe retenção de 7 dias. A migração reconstrói o índice de retenção após alterar a função; a operação exige planejamento de janela e autorização antes de qualquer aplicação operacional.

## Reversão planejada

Não há reversão segura automática depois de operações financeiras. A volta do código anterior pode ignorar tentativas parciais cujo `incident_id` é nulo e, assim, duplicar devoluções; preservar o bloqueio de escrita financeira enquanto o coordenador e o owner avaliam e conciliam cada obrigação, comprovante, tentativa e saldo. Não apagar tabelas, resolução, evidências nem colunas enquanto houver dados; preservar backup verificado e trilha de auditoria.

Com autorização expressa do owner, em janela sem sessões, restaurar primeiro a função `public.audit_retention_days` exatamente como na migração 150 e reconstruir `public.audit_logs_retention_idx` no mesmo procedimento para manter a classificação consistente. Em seguida, somente depois de conciliar as tentativas que o código antigo não consegue representar e validar saldos, poderá ser planejada a reversão do código e do esquema; a remoção de vínculos e tabelas exige plano de retenção, verificação independente e autorização específica. Não alterar o checksum de uma migração já aplicada: registrar qualquer reversão como nova migração.

`ALTER TABLE refunds` e as referências ficam travados até o commit da 155, inclusive durante o `REINDEX` não concorrente. `lock_timeout=3s` limita a espera para obter as travas, não a duração da reconstrução; estimar tamanho do índice, espaço e tempo e não iniciar com sessões ou escritas financeiras ativas.

## Pendência de interface

As operações de conciliação e resolução de legado exigem interface própria para superadmin no Financeiro. Até essa entrega, a equipe depende das rotas administrativas e o coordenador deve acompanhar a criação do card de tela; as validações e a auditoria permanecem no servidor.
