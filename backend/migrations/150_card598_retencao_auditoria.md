# Card 598: retenção da auditoria

Classifica `owner.terms_rollout_superseded` em sete dias, conforme o catálogo de auditoria. Preserva as demais classes. A transação bloqueia temporariamente escritas na auditoria e, se houver índice de retenção e registros anteriores dessa ação, reconstrói o índice. Usa `lock_timeout` de dois segundos. Avaliar janela e obter autorização antes de aplicar em qualquer ambiente persistente.
