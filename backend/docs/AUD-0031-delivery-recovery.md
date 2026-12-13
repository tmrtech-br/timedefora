# AUD-0031 — recuperação de entregas

Base: `eabf8e9` (origin/main, inclui AUD-0014 e a recuperação parcial de AUD-0031).
Não há migration: `notification_deliveries.next_attempt_at` é o vencimento da
reserva de cinco minutos enquanto `status='sending'`.

`process_deliveries` confirma o claim e depois revalida cada item pelo número da
tentativa. Mantém `FOR UPDATE SKIP LOCKED` durante o envio e a gravação de `sent`.
Isso impede a retomada concorrente inclusive quando o provedor demora mais que
o lease; a queda do processo libera o lock e o lease permite a recuperação.
Uma reserva substituída enquanto aguardava sua vez no lote não é enviada pelo
worker antigo. Leitura do template, renderização, envio e confirmação estão no
tratamento de erro de cada item. Falhar também ao registrar o erro deixa o lease
para recuperação e não interrompe os demais itens.

Quando o provedor retornou aceite, a recuperação de erro tenta persistir
`provider_message_id` e `sent_at` junto de `failed`. Nesse estado, `sent_at`
significa aceite conhecido, ainda sem confirmação final da fila (inclusive SMTP,
que não retorna ID). A próxima tentativa só confirma `sent`, sem enviar de novo.
Recibos conhecidos podem ser reconciliados mesmo depois de atingir max_attempts.
Uma reserva vencida sem recibo na última tentativa passa a `failed`, sem ampliar
o limite de envios; não permanece bloqueando account_deletion para sempre.
`account_deletion` continua bloqueando qualquer envio em andamento e limpando
as entregas não concluídas conforme sua regra existente.

O adaptador Resend recebe `Idempotency-Key: notification/<delivery.id>` em toda
tentativa da mesma entrega. A chave independe do contador de tentativas e do
worker. O contrato do provedor retém chaves por 24 horas:
https://resend.com/docs/dashboard/emails/idempotency-keys.
O teste usa HTTP simulado; não envia mensagens reais.

## Janela residual e custos

Não há transação distribuída entre PostgreSQL e provedor. Se o provedor aceitou,
mas o processo morreu ou o banco continuou indisponível antes de persistir o
recibo, SMTP genérico e dev podem repetir a mensagem na recuperação. Resend
deduplica a mesma requisição por 24 horas; recuperação posterior pode repetir.
Alterar template, remetente ou configuração do provedor entre tentativas não é
uma garantia de requisição idêntica: Resend pode recusar a reutilização da chave
com conteúdo diferente. `dedupe_key` evita duplicar a fila, não o envio remoto.
O fluxo é at-least-once dentro do orçamento de tentativas, sem promessa de
exactly-once entre sistemas. A transação por item mantém uma conexão e locks
durante o envio, atrasando exclusões concorrentes até finalizar esse envio;
isso preserva a barreira de lifecycle já utilizada por account_deletion.

## Evidência

`tests/test_aud0031_delivery_recovery.py` cobre crash após claim, lease válido e
vencido, última tentativa vencida, exceção ao carregar template, dois workers com
lease vencendo durante envio, erro PostgreSQL real ao gravar sent e falha também
ao registrar failed. O último cenário simula a deduplicação HTTP do Resend e
verifica que o segundo item continua sendo processado.

Na base, a suíte final da correção apresentou **6 falhas e 1 aprovação**:
template, última tentativa, concorrência, confirmação de aceite com/sem ID e
falha de banco com dedupe. Crash com lease já passava pela correção parcial.
As versões da base foram restauradas apenas para essa reprodução e as versões
corrigidas foram repostas em `finally`, sem checkout ou mudança de branch.

Validação no PostgreSQL descartável `127.0.0.1:55489/aud0031_test`:

```text
python -m pytest tests/test_aud0031_delivery_recovery.py tests/test_notificacoes.py tests/test_recuperacao.py tests/test_recovery_queues.py tests/test_repasses.py tests/test_aud0014_payout_identity.py tests/test_account_deletion.py -q --tb=short
120 passed (antes de ampliar o cenário de indisponibilidade para dois itens e parametrizar o recibo SMTP)

python -m pytest unit_tests/test_account_deletion.py unit_tests/test_profile_recovery_f4_unit.py unit_tests/test_voluntary_end_recovery.py unit_tests/test_payment_cancel_lock_order.py unit_tests/test_payment_prepare_review.py -q --tb=short
24 passed

python -m pytest tests/test_aud0031_delivery_recovery.py tests/test_notificacoes.py -q --tb=short
10 passed (versão final dos testes, após a reprodução na base)
```

A coleta inicial de todos os unitários junto das integrações não executou testes:
há módulos homônimos `test_account_deletion` e uma dependência `Cryptodome` do
ConsoleAgent ausente. Foram executados separadamente os unitários pertinentes.
Nenhuma configuração de teste foi alterada. Logs locais: `output/aud0031-*.txt`.
