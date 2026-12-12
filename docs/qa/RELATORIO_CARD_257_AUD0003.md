# Relatório de Execução QA — Card #257 (`AUD-0003`: Repasses ao Proprietário)

- **Data:** 2026-12-11
- **Card Trello:** `#257` (`https://trello.com/c/tfsCNouT`, relacionado `#260`) — executor sem acesso ao Trello (comentário pronto na Seção 5).
- **Worktree / Branch:** `E:\LocadoraOnline\_worktrees\AGY-QA-AUTOMACAO` / `fase5/googleai-qa-automacao` (atualizada com `git merge origin/main` em `a918d45`, sem alteração de código de produto ou dependências).
- **Escopo estrito:** Somente banco descartável local + pagamentos simulados (`PAYMENT_PROVIDER=simulated`, `EMAIL_PROVIDER=dev`, `APP_ENV=test`, `RUN_WORKER=false`). Nenhum teste contra produção, dinheiro real ou PS5 físico.

## 1. Verificação Fail-Closed do Ambiente Isolado

Todos os guardas do `#260`/`#267` foram validados antes da execução:

1. **Banco descartável (`qa_db_helper.py` + `tests/performance/helpers/safety.py`):**
   - `qa_db_helper.py verify`: `{"database": "locaplay_e2e_test", "server_addr": "127.0.0.1/32"}` (PostgreSQL 18 em `127.0.0.1:5438`, fora do repositório).
   - `safety.assert_safe_database_url(...)`: aprovado para `postgresql://postgres@127.0.0.1:5438/locaplay_e2e_test`.
2. **API e processo isolados (`env.ts` + `safety.py`):**
   - `GET http://127.0.0.1:8018/health`: `{"status":"ok","database":true,"env":"test","payment_provider":"simulated","payments_simulated":true,"email_provider":"dev","real_consoles_validated":false}`.
   - `safety.verify_qa_process_identity('http://127.0.0.1:8018')`: validou `cwd` no worktree `AGY-QA-AUTOMACAO` e variáveis seguras do processo Uvicorn.
   - `createQaBackendContext` (`env.ts` / `qaBackend.ts`): sonda ativa `API <-> DB` (`probe-binding`) aprovada em todas as suítes `[REAL]`.
3. **Suíte de guardas (`e2e/seguranca/env-guards.spec.ts`):** **`6 passed`** (1.6s).

## 2. Resultados Individuais por Cenário (Card #257)

Execuções realizadas após a última edição nos testes:
- `frontend/e2e/proprietario/aud0003-payouts.spec.ts` (`--project=chromium`, `E2E_RUN_ID=card257-run2`): **`6 passed, 2 failed`** (1.7m) — as 2 falhas são defeitos reais de produto em `CT-05` e `CT-06`.
- `backend/tests/test_repasses.py` (`venv313`, `TEST_DATABASE_URL=...5438/locaplay_e2e_test`): **`7 passed`** (15.09s).

| Cenário do Card #257 | Caso(s) Executado(s) | Status | Evidência Sanitizada |
|---|---|---|---|
| **(1) Agendar repasse R$20 e estornar o pagamento** | `CT-05` (estorno parcial R$10 direto) e `CT-06` (estorno total R$20 direto) | **REPROVADO (2 defeitos reais)** | **CT-05 (12.0s):** `POST /admin/payments/{pid}/refund` (`1000`) + `worker.tick()` conclui `refunds.status='completed'`, mas `owner_settlements.owner_cents` permanece `2000` (esperado `1000`). **CT-06 (12.8s — achado novo):** `POST /admin/payments/{pid}/refund` (`2000`) marca `payments.status='refunded'`, porém após `worker.tick()` `owner_settlements.status` permanece `'eligible'` (`2000`), deixando repasse aberto. |
| **(2) Agendar R$20 e reduzir apuração a R$10** | `CT-03` (via incidente), `CT-04` (redução direta + `worker.tick()`), `test_apuracao_reduzida_ajusta_repasse_e_nao_paga_valor_antigo` | **APROVADO** | **CT-03 (15.9s):** incidente resolvido com `owner_approved_cents=1000` + `worker.tick()` ajusta `owner_payouts.amount_cents` para `1000` e liquida `1000`. **CT-04 (21.9s):** redução para `1000` + `reconcile` ajusta repasse para `1000` (`awaiting_manual`) e liquida `1000`, sem valor antigo. |
| **(3) Tentar pagar apuração retida/cancelada** | `CT-01` (UI-Mock), `CT-03`, `CT-04`, `test_apuracao_retida_cancela_repasse_e_reativa_quando_volta` | **APROVADO** | **CT-04:** `held` e `cancelled` antes do worker retornam `409 settlement_changed` no `mark-paid`; após worker cancelar (`payout.status='cancelled'`), **CT-03/CT-04** retornam `409 payout_cancelled`. **CT-01 (1.2s):** UI não renderiza botão `Marcar como pago` na linha `cancelled`. |
| **(4) Repasse válido sem alteração posterior** | `CT-02`, `test_repasse_agendado_10_min_e_pago_manual` | **APROVADO** | **CT-02 (11.7s):** sessão encerrada + 12 min avançados no banco descartável gera `awaiting_manual` (`2000`); `mark-paid` retorna `200`, `owner_payouts.status='paid'`, `owner_settlements.status='paid'`, `amount_cents=2000`; `GET /owner/payouts` exibe `{status: 'paid', amount_cents: 2000}`. |
| **(5) Marcar como pago duas vezes (idempotência)** | `CT-02` (sequencial), `CT-04` (idempotência `intent_id` de estorno) | **APROVADO** | **CT-02:** segunda chamada sequencial `POST /admin/owner-payouts/{id}/mark-paid` retorna `409 already_paid`, mantendo `amount_cents=2000` e `payout_count=1`. **CT-04:** retry de estorno com mesmo `intent_id` retorna `200` com mesmo `id`; divergência de valor retorna `409 refund_intent_changed`. |
| **(6) Auditoria** | `CT-02`, `CT-03`, `CT-07` | **APROVADO** | `audit_logs` registra `owner.settlement_changed` (`to='eligible'`, `owner_cents=2000`), exatamente `1` `owner.payout_paid` por repasse liquidado (`table_name='owner_payouts'`, `has_actor=true`, `reason`, `details.amount_cents`, `details.proof_url`), além de `owner.payout_cancelled` e `owner.payout_adjusted` (`amount_cents=1000`). |
| **(7) Concorrência** | `CT-07` (`concurrent_ticks` + `Promise.all` `mark-paid`) | **APROVADO** | **CT-07 (11.9s):** 2 `worker.tick()` simultâneos mantêm `payout_count=1`; 2 `POST /admin/owner-payouts/{id}/mark-paid` simultâneos retornam exatamente `[{status: 200}, {status: 409, code: 'already_paid'}]`, com `1` único `owner.payout_paid` em `audit_logs`. |
| **(8) Revalidação sob lock** | `CT-04` (stale antes do worker) e `CT-08` (contenção real `FOR UPDATE`) | **APROVADO** | **CT-08 (11.6s):** transação auxiliar (`aud0003-lock-reduce`) segura `SELECT ... FROM owner_settlements ... FOR UPDATE` com `owner_cents=1000` por `800ms` enquanto `mark-paid` é enviado em paralelo; `mark-paid` aguarda o `COMMIT` do lock, revalida sob `FOR UPDATE` (`owner_payouts.py:176-179`) e rejeita com `409 settlement_changed`, preservando `payout.status='awaiting_manual'` e `0` `owner.payout_paid`. |

### Itens Não Exercitados / Pendentes (Nunca Declarados Aprovados)

- **Webhook externo de estorno (`payments.py:apply_status` com `refunded` / Mercado Pago real):** **PENDENTE/BLOQUEADO** neste card (apenas provedor simulado e estorno direto `/admin/payments/{pid}/refund` foram exercitados).
- **Provedor de repasse bancário real (Pix real):** **BLOQUEADO** por regra de segurança (`PAYMENT_PROVIDER=simulated`, `payout_provider='manual'`/`'sandbox'` apenas).

## 3. Defeitos de Produto Encontrados (Sem Alteração de Código de Produto)

1. **[CRÍTICO/ALTO][Novo Achado — `CT-06`] Estorno total direto (`/admin/payments/{pid}/refund`) não atualiza `owner_settlements` nem cancela o repasse**
   - **Evidência:** Em `CT-06`, após agendar repasse de R$20 (`2000`), `POST /admin/payments/{pid}/refund` com `amount_cents=2000` concluiu (`payments.status='refunded'`), mas após `worker.tick()` `owner_settlements.status` continuou `'eligible'` (`owner_cents=2000`).
   - **Causa raiz verificada:** `backend/app/services/payments.py:_finish_refund` (L252–270) não chama `owner_settlements.refresh(conn, p['reservation_id'])`, ao contrário de `apply_status` (L172). Risco financeiro direto: permite pagar o proprietário mesmo após devolução integral ao cliente.
2. **[ALTO][Já comentado no AUD-0003 — `CT-05`] Estorno parcial direto (`/admin/payments/{pid}/refund`) não reduz `owner_settlements.owner_cents`**
   - **Evidência:** Em `CT-05`, estorno parcial de `1000` sobre R$20 manteve `owner_settlements.owner_cents=2000` e `owner_payouts.amount_cents=2000` após `worker.tick()`.
   - **Causa raiz verificada:** `payments.py:_finish_refund` (L252–270) não chama `owner_settlements.refresh`, e `owner_settlements.py:refresh` (L27–29) usa `base = reservation['total_cents']` sem abater estornos concluídos na tabela `refunds`.

## 4. Riscos Identificados

- **Risco financeiro imediato:** Qualquer estorno administrativo direto (`POST /admin/payments/{pid}/refund`), **tanto parcial quanto total**, feito após o término da sessão não invalida nem reduz a apuração em `owner_settlements`, permitindo liquidação indevida de repasse para reserva já estornada.
- **Risco de cobertura:** Caminho real de webhook Mercado Pago (`apply_status` + `MP_ACCESS_TOKEN`) e envio real de Pix não foram exercitados em ambiente isolado.

## 5. Comentário Pronto para Colar no Card #257 (Trello)

> **QA Integração Repasses (`AUD-0003` / Card #257)** — Executado na branch `fase5/googleai-qa-automacao` em ambiente isolado fail-closed (PostgreSQL descartável `127.0.0.1:5438/locaplay_e2e_test`, API `APP_ENV=test` em `127.0.0.1:8018`, pagamentos simulados, guardas `env.ts`/`qa_db_helper.py`/`safety.py` verificados; `env-guards` `6/6` OK; `backend/tests/test_repasses.py` `7/7` OK; `aud0003-payouts.spec.ts` `6/8` aprovados, `2` falhos por defeito real de produto):
>
> - **(1) Agendar R$20 e estornar pagamento — REPROVADO (2 defeitos reais):**
>   - *Estorno parcial R$10 (`CT-05`):* já reportado no `AUD-0003` — `owner_settlements.owner_cents` permanece `2000` (esperado `1000`).
>   - *Estorno total R$20 (`CT-06` — achado novo):* `POST /admin/payments/{pid}/refund` (`2000`) muda `payments.status` para `refunded`, porém `owner_settlements.status` permanece `'eligible'` (`2000`) mesmo após `worker.tick()`. Causa: `backend/app/services/payments.py:_finish_refund` (L252–270) não chama `owner_settlements.refresh(conn, p['reservation_id'])`, e `owner_settlements.py:refresh` (L27–29) não deduz estornos da tabela `refunds`. **Sugestão: criar card de correção de produto para `_finish_refund` + `owner_settlements.refresh`.**
> - **(2) Agendar R$20 e reduzir apuração a R$10 (`CT-03`, `CT-04`) — APROVADO:** ajuste via incidente (`owner_approved_cents=1000`) e via redução direta + `worker.tick()` ajusta `owner_payouts.amount_cents` para `1000` e liquida exatamente R$10.
> - **(3) Tentar pagar apuração retida/cancelada (`CT-01`, `CT-03`, `CT-04`) — APROVADO:** `held`/`cancelled` antes do worker bloqueia com `409 settlement_changed`; após worker cancelar bloqueia com `409 payout_cancelled`; UI oculta botão de pagar.
> - **(4) Repasse válido sem alteração posterior (`CT-02`) — APROVADO:** `mark-paid` liquida `2000` (`200`), marca `settlement='paid'` e exibe `paid` em `/owner/payouts`.
> - **(5) Marcar como pago duas vezes / idempotência (`CT-02`) — APROVADO:** 2ª chamada retorna `409 already_paid` sem duplicidade.
> - **(6) Auditoria (`CT-02`, `CT-03`, `CT-07`) — APROVADO:** `owner.settlement_changed`, único `owner.payout_paid` com ator/comprovante/valor, `owner.payout_cancelled` e `owner.payout_adjusted`.
> - **(7) Concorrência (`CT-07`) — APROVADO:** `worker.tick()` concorrente mantém 1 único repasse (`payout_count=1`); dois `mark-paid` simultâneos retornam `[200, 409 already_paid]` com 1 único `owner.payout_paid`.
> - **(8) Revalidação sob lock (`CT-04`, `CT-08`) — APROVADO:** contenção real de lock `FOR UPDATE` em `owner_settlements` alterando para `1000` faz o `mark-paid` paralelo aguardar o commit, revalidar sob lock e rejeitar com `409 settlement_changed`, sem pagar R$20 antigo.
> - **Não exercitados (pendentes):** webhook real Mercado Pago / Pix real (bloqueado por escopo simulado).
