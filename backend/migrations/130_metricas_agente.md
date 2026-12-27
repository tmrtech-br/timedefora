# 130: métricas do PC do agente (card 547)

- Somente aditiva: cria `agent_metric_samples` (RLS ligada, sem acesso do navegador).
- Pode ser aplicada antes ou depois do backend: sem a tabela, o heartbeat segue respondendo e só
  registra um aviso no log.
- Desfazer: voltar o backend. A tabela pode ficar; não afeta a versão antiga.
