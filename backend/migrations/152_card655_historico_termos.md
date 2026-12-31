# Migração 152: histórico público dos termos (card 655)

**Não aplicada em produção.** Aplicar antes de reiniciar a API, com o ok do dono. Sem ela, o código segue
funcionando: o histórico mostra só a versão vigente e a publicação recusa o campo "o que mudou".

- Duas colunas opcionais em `policy_documents` (`change_summary`, `archived_body`). Sem preenchimento retroativo:
  o arquivo começa nas versões publicadas depois da migração (as anteriores são rascunhos de antes do lançamento).
- Reversão: `alter table public.policy_documents drop column change_summary, drop column archived_body;`
  (perde o texto arquivado e os resumos; os aceites guardam o próprio texto e não são afetados).
