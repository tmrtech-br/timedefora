# MEL-0012B — PR 0: proteção de refund contra reversão

> Histórico da primeira entrega (`ad8720e`). O estado final após revisão A1/A2/A3/A4/A7 está em `output/mel0012b_pr0_revisao.md`; em particular, a chamada ao gateway agora ocorre fora de qualquer transação local.

Sessão: `7b1b0de3-ff2c-494e-8728-acdf5b3c027b`. Task: `task_08ca88d45d71`.
Branch: `fase12/codex-MEL-0012B-pr0`, criada de `origin/main` (`8f1c3b788ee2ad699e58223759f808e16249dbcd`).
Escopo sensível, conforme autorização específica do despacho: implementação, commit, push e PR sem etiquetas; revisão independente e aprovação humana continuam pendentes.

## Alterações

- `backend/app/services/payments.py:318`, `_dispatch_refund`: reivindicação na ordem reserva → pagamento → refund, incluindo `payments FOR UPDATE`. Pagamento diferente de `approved` impede envio. Refund ainda `requested` vira `failed`, com motivo e auditoria; linha, intenção e chave `refund-<id>` são preservadas.
- O envio revalida a situação e o lease em nova transação e mantém os mesmos locks durante a chamada ao fake/gateway. Isso fecha também a janela entre o commit da reivindicação e a chamada, serializando com `apply_status`.
- `backend/app/services/payments.py:371`, `_complete_dispatched_refund`: revalidação antes da conclusão. Se o pagamento mudou após o envio, mantém `processing`, registra ID externo e motivo auditado, limpa o lease para suspender replay automático e exige conciliação. Não recalcula repasse nem notifica conclusão nessa situação.
- `backend/app/services/payments.py:305`, `_hold_reversed_refund`: refund anteriormente `processing` nunca vira `failed` apenas por reversão, pois pode ter sido aceito antes de um timeout/crash. Seu saldo permanece comprometido.
- `backend/app/services/payment_providers.py:113`, `MercadoPagoProvider.refund`: exige objeto JSON, ID não vazio com tipo string/inteiro e `status=approved`. JSON inválido, ID ausente ou status inesperado gera `mp_refund_unknown`; o serviço preserva `processing` e a chave original.
- Teste existente de cancelamento ganhou uma verificação mais forte: o provedor permanece sem chamadas enquanto a reserva está travada. Nenhuma asserção financeira foi removida.

## Evidências

Somente fake/simulated provider. PostgreSQL 18 exclusivo deste worktree, iniciado em `127.0.0.1:55492`, diretório `output/pgdata-mel12b`, bancos descartáveis `bug261_test` e `mel12b_test`. Fixture financeira cria/remove schemas isolados; integração instala o schema de teste com as migrations já existentes, sem criar ou modificar migration do produto.

Ambiente Python 3.13 isolado em `output/venv-mel12b`, dependências de desenvolvimento do backend e dependências de importação do agente. Nenhum driver de controle virtual foi instalado.

- Antes: testes novos do adaptador contra a implementação original: **8 falharam, 1 passou**. Regressões novas PostgreSQL contra `origin/main`: **6 falharam, 2 passaram**, incluindo chargeback pré-envio, reversão na conclusão, resultado anterior incerto e concorrência sem serialização.
- Depois: seleção inicial de pagamentos/locks (`test_mel0012b_refunds.py`, `test_mel0012b_refund_postgres.py`, `test_bug287_refund_postgres.py`, `test_payment_lock_order_postgres.py`): **52 passaram**. Depois foi acrescentado o caso entre commit da reivindicação e envio, incluído na suíte completa abaixo.
- `DATABASE_URL=postgresql://postgres@127.0.0.1:55492/mel12b_test`, `PAYMENT_PROVIDER=simulated`, `BUG261_TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:55492/bug261_test`, `PYTHONPATH=backend`; `output/venv-mel12b/Scripts/python.exe -m pytest -q --tb=short -o faulthandler_timeout=30 backend/unit_tests`: **1326 passaram; 21 subtests passaram; 1 warning de depreciação**, 36,31 s.
- `TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:55492/mel12b_test`, `PGTZ=America/Fortaleza`, `PYTHONPATH=backend`; `output/venv-mel12b/Scripts/python.exe -m pytest -q --tb=short backend/tests/test_pagamentos.py backend/tests/test_recovery_queues.py`: **31 passaram; 1 warning de depreciação**, 56,19 s.
- `git diff --check`: sem erros.

Os logs completos são locais e ignorados pelo Git: `output/mel0012b_baseline.txt`, `output/mel0012b_unit_tests.txt`, `output/mel0012b_payment_tests.txt`.

## Limites e notas para revisão

- Locks durante o envio podem durar até o timeout HTTP de 20 s. A validação e a chamada precisam compartilhar os locks para garantir a ordem local contra `apply_status`; isso não torna gateway e banco atomicamente consistentes.
- Reversão com envio possível/confirmado permanece em conciliação manual, com `attempt_until=null`; este PR não implementa consulta externa de refund nem libera o saldo incerto.
- A primeira execução ampla foi interrompida por espera de pool em teste de worker: `test_profile_worker_c1.py` não simula `operational_leases.recover_orphans`, que usa `DATABASE_URL` padrão quando ausente. A execução conclusiva fixou explicitamente o banco descartável. Esse contrato fora do card não foi alterado; não há evidência de sucesso de conexão ou escrita na tentativa inicial.
- Sem pagamento real, alteração de cálculo/repasse, migration nova, deploy ou reinício de API/ConsoleAgent. Regressivo centralizado e hardware não foram executados.
- Contrato de sucesso do gateway conferido na documentação oficial: [Criar reembolso](https://www.mercadopago.com.br/developers/pt/reference/online-payments/checkout-api-payments/create-refund/post), resposta com `status=approved` e ID de refund.
- Etiquetas `sensivel`/`claude-aprovado` e pedido de aprovação `thiago-aprovado` com link do PR ficam com o coordenador, conforme despacho. Sem autoaprovação ou merge.
