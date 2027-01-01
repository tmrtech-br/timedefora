# Card 683: registro de análise de comissão retida

A migração aditiva cria ciclos e histórico, sem calcular vencimentos ou movimentar dinheiro. Retenções existentes recebem ciclo no instante da migração; a contestação bancária é identificada pelo pagamento não duplicado contestado ainda não liberado, mesmo que outra causa tenha prioridade no texto. Alterar a causa depois não reinicia o prazo original.

Antes de aplicar fora de testes, o coordenador deve obter autorização operacional e garantir que `streamer_review_holidays` esteja cadastrado em `global_settings` com os feriados nacionais pertinentes, inclusive aos anos alcançados pelo prazo. Esse registro deve existir antes de executar a migração 153: o backfill congela a lista existente naquele instante e não incorpora alterações posteriores. A API desta versão e o esquema novo não precisam estar ativos para preparar esse dado operacional; a forma segura de cadastro e a autorização devem ser definidas pelo coordenador, sem executar escritas em produção por este executor.

A lista padrão vazia não representa calendário validado. Se a migração for executada sem a lista completa, os ciclos existentes terão calendário incompleto e será necessária decisão explícita sobre correção auditada antes do pacote de cálculo; não inferir que não há feriados. Os ciclos novos também fotografam a lista disponível no momento da retenção, devendo o superadmin mantê-la atualizada antes do início de cada ciclo.

A remoção das tabelas descarta histórico e não é rollback seguro depois do uso. O cálculo de dias úteis e o fuso America/Sao_Paulo pertencem ao pacote posterior.
A reaplicação é impedida pelo executor transacional de migrações e seu registro schema_migrations; não executar este arquivo manualmente uma segunda vez.
