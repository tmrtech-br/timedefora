# Card 683 pacote 3 — liberação automática

A migração 154 é aditiva e deve ser aplicada somente com autorização operacional, backup e sequência de publicação verificada pelo coordenador. O parâmetro `streamer_review_auto_release_enabled` é falso por padrão; não ativar sem ordem do dono. Nenhuma transferência, estorno, compensação ou abatimento Pix é executado por este pacote; o card 661 trata compensação posterior.

A tabela de evidências é separada da fotografia original e seus registros são imutáveis. Retenções antigas classificadas por 153 como bancárias conservam essa evidência; as demais são marcadas como desconhecidas para revisão manual, pois não é possível provar retrospectivamente ausência de estorno ao início. Novos ciclos fotografam os fatos iniciais de contestação, estorno no intermediador e devolução recusada, inclusive se houver motivo prioritário diferente. Ações superadmin de correção de calendário acrescentam registros auditados sem sobrescrever a fotografia anterior.

O job exige atributo de atraso manual, prazo transcorrido, calendário não vazio com cobertura por ano, e ausência de incidente, cancelamento, estorno pendente ou remarcação em aberto. Reavalia os fatos com travas antes de tornar a comissão elegível, preserva valor, registra auditoria e não executa repasse. A comprovação de cobertura por ano é a regra operacional aprovada; ela não verifica se a lista contém todos os feriados nacionais, e o superadmin é responsável pelo conteúdo informado.

Reverter removendo tabelas perderia as evidências e registros de liberação e não é seguro após uso. O coordenador deve planejar rollback com preservação de histórico e revisar os riscos de fila e concorrência no CI e na revisão independente.
