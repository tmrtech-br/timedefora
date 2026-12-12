# MEL-0012 — projeto de estorno proporcional (não implementado)

Decisão P9 do owner, 12/12/2026: descartar vídeo quando o perfil não estiver confirmado e ressarcir proporcionalmente o tempo sem poder jogar. Esta proposta depende de decisão financeira do owner antes de qualquer alteração em pagamentos, banco, mensagens ou regra de compensação. Nenhuma chamada financeira foi executada.

## Contratos existentes

- `backend/app/services/profile_guard.py:apply_status`: valida sessão, versão, timestamp e geração; abre `profile_interrupted_at`/`profile_unavailable_since`, revoga tokens e aceita recuperação somente com prova nova. É a origem confiável da causa, nunca um relato financeiro do navegador.
- `backend/app/services/console_reconnect.py:_apply_status`, `_credit_outage`, `close_on_end`: ledger `session_console_outages`, extensão do contrato quando a agenda permite e acúmulo de `game_sessions.uncredited_seconds`. `profile_guard.apply_status` já encaminha indisponibilidade de perfil ao mecanismo de queda; criar outro contador somando duração duplicaria o direito.
- MEL-0046: `_credit_outage` calcula crédito limitado pela próxima ocupação/capacidade e guarda saldo não compensado para revisão; `incident` abre incidente e notifica. `backend/migrations/073_profile_recovery.sql` e `backend/app/seed.py` mantêm expressamente “sem estorno automático”. Essa regra continua vigente até aprovação da mudança.
- `backend/app/services/sessions.py`: bloqueio de acesso, encerramento e consulta do estado. Encerramento deve consolidar intervalos abertos uma única vez; consulta de estado não deve executar pagamentos.
- `backend/app/services/recovery.py`: `_root` encontra a reserva paga original; `_paid` encontra pagamento aprovado; `lock_reservation` trava reserva/raiz e pagamentos na ordem canônica; `eligibility` calcula minutos recuperáveis e desconta refunds comprometidos; `refund` executa escolha explícita do cliente via `payments.create_refund`. A fórmula atual arredonda minutos e usa teto em centavos. Não reutilizá-la silenciosamente como cálculo proporcional em segundos.

## Intervalos, atribuição e ausência de dupla contagem

Propor um ledger persistente de indisponibilidade com início/fim UTC do servidor, sessão/reserva/console, causa(s), geração/prova, origem da evidência e revisão. Abrir no primeiro status validado de perfil não confirmado, mantendo o mesmo início em heartbeats repetidos. Fechar somente após prova nova e primeiro quadro do jogador da geração autorizada, ou no encerramento/limite contratual. Não fechar apenas porque o agente reconectou ou porque apareceu o título esperado. Prova do agente e primeiro quadro do jogador são eventos distintos; preservar esse intervalo entre ambos.

Usar intervalos semiabertos `[início,fim)`, recortados ao tempo pago efetivamente contratado. Unir intervalos sobrepostos de perfil e queda de vídeo antes de medir duração. Causas podem coexistir, mas cada segundo tem um único destino econômico. Reconciliar esse ledger com `session_console_outages`, crédito de agenda, remarcações e estornos existentes; não somar novamente `profile_unavailable_since` a `uncredited_seconds`. Um contador agregado não prova a causa nem permite deduplicação histórica: saldo legado sem evidência de intervalo vai para revisão manual.

Somente identificar o perfil divergente em metadados técnicos mínimos; não persistir nomes OCR, imagens ou identificadores de conta pessoais no ledger financeiro. Eventos atrasados não podem retroagir o início sem limite/evidência; timestamp inválido ou inconclusivo exige revisão. Repetição de eventos, restart e nova geração não criam outro direito sobre o mesmo intervalo.

## Cálculo proposto e decisão pendente

`P` = centavos efetivamente pagos da reserva raiz após descontos; `T` = segundos pagos da raiz, excluindo bônus/extensões gratuitas; `U` = duração da união dos intervalos elegíveis ainda sem compensação econômica. Todos limitados ao contrato pago e à disponibilidade efetivamente perdida. Validar `P >= 0`, `T > 0`, duração finita e `0 <= U <= T`; inconsistência bloqueia concessão e abre revisão.

Direito acumulado proposto: `D = min(P, floor(P * U / T))`, usando inteiros/racionais, sem float. Incremento = máximo de zero entre `D` e o que já foi reservado/concedido para esse mesmo direito. Arredondar uma vez no acumulado, não por heartbeat/incidente; frações de centavo permanecem no acumulado. O piso difere do teto hoje usado por `recovery.eligibility`: owner deve aprovar explicitamente a política, podendo optar pelo teto acumulado. Exemplo com piso: R$ 12,00 por 3.600 s, 90 s elegíveis resultam em R$ 0,30; duas causas sobre os mesmos 90 s continuam em R$ 0,30.

Capacidade financeira restante = pago menos todos os estornos `requested`, `processing`, `completed` e compromissos concorrentes/remarcações equivalentes, com conciliação por direito. Estorno falhado/cancelado só libera reserva após confirmação do provedor. Chargeback, pagamento divergente, saldo negativo e cadeia de remarcação inconclusiva bloqueiam execução automática. Nunca ressarcir bônus, taxas não reembolsáveis sem política aprovada ou valor superior ao efetivamente pago; política de taxas e repasse ao proprietário exige definição do owner.

**Escolha que o owner precisa fechar:**

1. Ressarcir apenas o saldo sem compensação de tempo do MEL-0046, preservando a extensão já concedida; ou
2. Ressarcir todo tempo indisponível por perfil, substituindo a compensação de tempo desse intervalo. Extensões já consumidas não podem ser cobradas de volta silenciosamente; casos legados exigem revisão explícita.

Recomendação operacional inicial: opção 1, com aprovação humana de cada proposta. A decisão P9 garante o direito proporcional, mas não define se a extensão de tempo pode coexistir com dinheiro. Não presumir autorização para compensar duas vezes nem implementar um fluxo automático antes dessa definição.

## Fluxo futuro, idempotência e auditoria

1. Detecção e recuperação gravam fatos técnicos; nenhuma transferência nesse caminho. Consolidar proposta ao recuperar/encerrar, congelando os intervalos e a versão da política.
2. Sob as travas financeiras existentes, calcular direito acumulado e reserva do incremento; chave única persistente por pagamento, tipo de direito e revisão, mais vínculo único dos intervalos consumidos. Bloquear simultaneidade com remarcação e estorno administrativo; manter ordem canônica de locks. Duas solicitações concorrentes devem produzir uma única reserva financeira.
3. Owner/financeiro autorizado aprova ou rejeita proposta com motivo, valor, intervalos, compensações anteriores e vínculo à reserva. Cliente manifesta escolha quando aplicável ao contrato atual de recuperação. Agente, desenvolvedor e OCR não aprovam concessões.
4. Executar via serviço existente de pagamentos, usando uma chave estável no provedor e padrão outbox/reconciliação para commit local, timeout e callback. Repetir com a mesma chave após resposta desconhecida; nunca criar um novo estorno antes de consultar o anterior.
5. Registrar estados `proposto`, `aprovado`, `reservado`, `enviado`, `confirmado`, `rejeitado`/`falhou`, ator, timestamps, política, cálculo inteiro, eventos de origem, idempotency key e identificador do provedor. Auditoria append-only; correções geram revisão e preservam histórico. A proposta não autoriza migrar schema.

Automatização futura exige flag financeira separada, desligada por padrão, teto por sessão/pagamento/dia, segregação de aprovação, reconciliação e alerta de volume anômalo. Desligar a flag impede novos envios, mas mantém processamento/reconciliação de compromissos já enviados. Owner aprova textos ao cliente e a substituição explícita de “sem estorno automático”.

## Riscos e testes exigidos antes de implementar

- União de intervalos perfil/vídeo, intervalos adjacentes, múltiplas gerações, eventos fora de ordem/repetidos, restart, primeira conexão, reconfirmação sem quadro e saída do jogador durante bloqueio.
- Crédito integral/parcial de agenda, próxima reserva/capacidade, saldo MEL-0046 legado, bônus, contrato expirado e remarcação em cadeia; preservar segundos já compensados e limite ao pago.
- Cálculo inteiro em frações de segundo/centavo, `T=0`, desconto integral, teto acumulado versus piso aprovado, repetição de incidentes pequenos e somatório limitado ao pagamento.
- Concorrência entre recuperação, estorno administrativo, chargeback e dois aprovadores; unicidade local e chave do provedor. Timeout depois de aceite, callback repetido/fora de ordem e rollback após reserva não podem duplicar dinheiro.
- Autorização financeira, auditoria sem dados pessoais, rejeição/expiração de proposta e reconciliação de falhas. Testes com pagamento falso/sandbox isolado, nunca produção.

Pendências para o coordenador: decisão do owner sobre substituição de crédito de tempo, arredondamento, taxas/repasse e quem aprova; revisão financeira e humana independente; depois, card próprio sensível com migração e testes transacionais. Parte B permanece exclusivamente projeto.
