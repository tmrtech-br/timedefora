# Card 666 pacote 1 — parceria do streamer e retenção por fraude

Migração 158, aditiva: quatro tabelas novas, sem preenchimento e sem alterar linhas existentes. Aplicar só pelo coordenador, com a guarda operacional e backup. Depende de 127, 153 e 154. Os números 155, 156 e 157 pertencem a outros cards em andamento.

Ordem de publicação: aplicar a migração antes do código. O código novo consulta `streamer_fraud_holds` em toda apuração de comissão.

## Reversão

1. Antes de voltar o código, decidir todas as retenções por fraude abertas (`select id, reservation_id from streamer_fraud_holds where status='open'`). O código antigo não conhece essa retenção e permitiria liberar a comissão pela revisão comum. Listar também as confirmadas em venda ainda sem comissão (`select h.id, h.reservation_id from streamer_fraud_holds h where h.status='confirmed' and not exists (select 1 from streamer_commissions c where c.reservation_id=h.reservation_id)`): o código antigo criaria a comissão como liberada. Guardar essa lista e, assim que cada uma for apurada, rejeitá-la na revisão comum antes de qualquer repasse (ou manter o código novo até que todas estejam apuradas).
2. Anotar as pausas e os avisos em andamento (`select streamer_id, state, pause_until, effective_date from streamer_partnerships where state <> 'ended' and (paused_at is not null or exit_origin is not null)`). Com o código antigo não há reativação aos 30 dias nem encerramento na data: a equipe precisa tratar cada caso manualmente.
3. Voltar o código. As tabelas podem ficar: o código antigo as ignora.
4. Só depois, se for mesmo necessário, remover gatilhos e tabelas. Isso apaga o histórico e as provas; preferir preservar.

Se o código for publicado de novo depois de um período revertido, o estado gravado pode divergir de `streamers.status` (alterado pelo painel antigo). Não há preenchimento automático: conferir as linhas do passo 2 contra `streamers.status` e, quando divergirem, vale o dado mais novo (atualizar a linha, não ignorar o conflito).
