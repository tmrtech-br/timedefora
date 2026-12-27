# Card 562 — resultado

- O aviso de problema transitório do preparo é exibido sem frases aleatórias, mantendo a reserva e as tentativas automáticas e oferecendo acesso ao suporte. O aviso reconhece console ocupado, falta de resposta e indisponibilidade do serviço de controle.
- Uma falha terminal já elegível continua usando o fluxo existente de recuperação, que apresenta horários compatíveis do mesmo jogo. Por decisão posterior do coordenador, cancelar o preparo ativo para antecipar a remarcação fica fora desta entrega.
- O texto de reconexão existente distingue falha de serviço de problema da rede do jogador em `frontend/src/lib/consoleConnectionText.ts`.
- Backend: 61 testes isolados passaram, com CPU média prévia de 30,0%. Frontend: seis testes direcionados e um teste de navegador passaram; neste último a CPU média prévia foi 44,8%. Uma tentativa anterior em `127.0.0.1:3037` falhou com HMR bloqueado, corrigida ao executar em `localhost:3037`. Não houve teste em banco, console ou serviço reais.
- Reembolso real não foi acionado nem implementado. A política de reembolso, incluindo condições, valores e prazos, depende de decisão do dono; o fluxo financeiro existente não foi alterado.
- Validação pelo dono fica pendente de entrega e revisão: simular falha transitória e conferir aviso e suporte; em falha terminal elegível, conferir as opções existentes de remarcação na sala de espera.

## Limitação técnica

O descarte de resultado tardio e a limpeza operacional são caminhos separados. O encerramento da tentativa em `preparation._ensure_now` limpa a trava em `finally`, enquanto `operational_leases.cleanup_preparation` pode retornar sucesso quando não há concessão identificada. Isso não constitui, por si só, confirmação de limpeza para liberar uma nova reserva.

Para outro card, propor estado persistente de solicitação e recibo, contrato autenticado que vincule reserva, tentativa, geração e agente, e serialização entre admissão, cancelamento e remarcação. Uma alternativa seria usar `global_settings`, já usado pelo ledger, para persistir a solicitação e o recibo na transação de liberação; ela exige avaliar ordem de locks, crescimento de registros, compatibilidade dos agentes e recuperação após queda. Testes integrados devem cobrir concorrência, recibo ausente ou divergente, timeout, falha, reenvio, confirmação idempotente e ausência de remarcação antecipada. Sem suporte do agente ou evidência confiável, manter bloqueado e encaminhar ao suporte.
