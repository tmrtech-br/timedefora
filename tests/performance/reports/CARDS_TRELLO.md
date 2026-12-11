# Cards Trello Prontos para Cadastro (Sem Acesso Direto ao Trello)

> Conforme `AGENTS.md`, o AGY não acessa o Trello. Os cards abaixo estão prontos para cadastro pelo Claude ou ChatGPT. **Nenhum defeito de produto foi corrigido nesta atividade.**

---

## Card 1 — [CRÍTICO / SEGURANÇA FINANCEIRA] Deadlock no PostgreSQL entre cancelamento de reserva e confirmação simultânea de pagamento

- **Severidade:** Alta / Crítica (HTTP 500 / `psycopg.errors.DeadlockDetected` `40P01`)
- **Funcionalidade:** Cancelamento de reserva (`POST /reservations/{rid}/cancel`) x Confirmação de pagamento (`POST /payments/simulated/{pid}/notify` ou webhook).
- **Commit / Ambiente:** `0eb32f3`, ambiente isolado PostgreSQL 18.4 (`locaplay_perf_test`), reproduzido por `tests/performance/concurrency/test_concurrency_critical.py::test_ct_conc_004_cancelamento_e_pagamento_simultaneos`.
- **Passos para reproduzir:**
  1. Criar reserva e iniciar checkout (`POST /reservations/{rid}/checkout`).
  2. Disparar simultaneamente (via `Barrier(2)` em threads distintas) `POST /reservations/{rid}/cancel` e `POST /payments/simulated/{pid}/notify` (`outcome="approved"`).
- **Resultado esperado:** Uma das operações conclui e a outra retorna conflito/estado consistente ou realiza reembolso automático, sem erro 500 nem deadlock no banco.
- **Resultado atual:** PostgreSQL detecta deadlock (`DeadlockDetected: Process ... waits for ShareLock on transaction ... while locking tuple in relation "payments"`) em `backend/app/routers/play.py:227` -> `backend/app/services/scheduling.py:875`.
- **Causa provável (fatos vs hipótese):**
  - *Fato:* `cancel` adquire lock na tabela `reservations` e depois executa `UPDATE payments ...` em `scheduling.py:875`; a confirmação de pagamento adquire lock em `payments` e depois atualiza `reservations`.
  - *Hipótese:* Ordenação inversa de locks (`reservations -> payments` vs `payments -> reservations`) gera ciclo de espera quando ambas as transações rodam concorrentemente.
- **Sugestão de encaminhamento (Claude/Codex):** Padronizar a ordem de aquisição de locks (`FOR UPDATE`) entre `reservations` e `payments` (ex.: sempre travar `reservations` antes de `payments`) e adicionar teste de regressão `CT-CONC-004`.

---

## Card 2 — [ALTA / PERFORMANCE - BUG-0093] Saturação do pool de conexões (`DB_POOL_MAX_SIZE=10`) e dupla conexão por requisição no `security_middleware`

- **Severidade:** Alta (relacionar ao **BUG-0093**)
- **Funcionalidade:** Middleware de segurança (`backend/app/main.py:96-97`) e pool de conexões (`backend/app/core/db.py:38`, `backend/app/config.py:49`).
- **Commit / Ambiente:** `0eb32f3`, API `uvicorn` (1 processo) + PostgreSQL 18.4 isolado.
- **Carga aplicada:** Teste de carga (`load_report.json`) e estresse (`stress_report.json`).
- **Resultado esperado:** P95 <= 500 ms e P99 <= 1.000 ms sob 100 VUs, com escala linear até o limite de CPU.
- **Resultado atual:**
  - Pool atinge teto de 12 conexões (`10 gerais + 2 heartbeat`) já em 25–50 VUs.
  - Em **100 VUs** (`carga_elevada`): P95 = **725,52 ms** (> 500 ms), P99 = **6.300,92 ms** (> 1.000 ms).
  - Em **200 VUs** (`carga_avancada`): vazão colapsa de **89,58 RPS** para **49,79 RPS**, P50 = **1.124,67 ms**, P95 = **2.060,09 ms**, P99 = **44.594,82 ms**.
  - Em **Estresse 100 VUs** (`think_ms=100ms`): P95 = **26.086,11 ms** (gatilho de interrupção automática).
- **Causa provável (fatos vs hipótese):**
  - *Fato:* `security_middleware` (`backend/app/main.py:96-97`) executa `await run_in_threadpool(_maintenance_status)` em quase todas as rotas, abrindo uma transação `tx()` (1 conexão do pool de 10) antes mesmo de a rota abrir sua própria transação `tx()`.
  - *Hipótese:* Sob concorrência > 40–50 VUs, duas conexões sequenciais por requisição + pool máximo de 10 conexões causam fila longa no `psycopg_pool` e saturação do threadpool do AnyIO.
- **Sugestão de encaminhamento (Claude/Codex):** Cachear `_maintenance_status` em memória com TTL curto (ex.: 2–5s) invalidado no endpoint de alteração de manutenção, evitando ida ao banco a cada requisição, e revisar dimensionamento de `DB_POOL_MAX_SIZE` e workers Uvicorn.

---

## Card 3 — [MÉDIA / CAPACIDADE AGENTE] Degradação linear de tempo de codificação `libx264` e consumo de RAM em 5–6 sessões PS5 simuladas

- **Severidade:** Média
- **Funcionalidade:** Codificação de vídeo WebRTC no `ConsoleAgent` (`agent/consoleagent/video_encoder.py`).
- **Commit / Ambiente:** `0eb32f3`, benchmark simulado (`test_agent_capacity_sim.py`), 720p @ 30 FPS sintético.
- **Resultado esperado:** Manter tempo de encode P95 bem abaixo do orçamento de quadro (33,3 ms @ 30 FPS) e RAM controlada para até 6 sessões simultâneas.
- **Resultado atual:**
  - `1 sessão`: `enc_p95 = 5,32 ms`, `RAM = 75,44 MB`, `over_budget = 3`
  - `4 sessões`: `enc_p95 = 20,12 ms`, `RAM = 1.320,62 MB`, `over_budget = 9`
  - `5 sessões`: `enc_p95 = 28,56 ms`, `RAM = 1.682,10 MB`, `over_budget = 32`
  - `6 sessões`: `enc_p95 = 32,85 ms` (no limite de 33,3 ms), `RAM = 2.784,17 MB`, `over_budget = 62`
- **Nota:** Sessões simuladas sem PS5 físico; em jogo real com captura HDMI/Chiaki e áudio, a margem em 5–6 sessões via CPU (`libx264`) será ainda menor. Recomenda-se validar `NVENC` em bancada física antes de habilitar 6 sessões simultâneas em produção.
