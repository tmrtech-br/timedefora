# Relatório de Testes Críticos de Concorrência

**Alvo:** PostgreSQL 18.4 isolado (`127.0.0.1:5439/locaplay_perf_test`) + FastAPI `TestClient`  
**Commit:** `0eb32f3`  
**Comando:** `pytest -v -c backend/pytest.ini tests/performance/concurrency/test_concurrency_critical.py`  
**Resultado geral:** **10/11 passaram**, **1 falhou por defeito real comprovado (`CT-CONC-004`)**.

## 1. Matriz de Resultados

| Caso | Descrição | Carga / Threads | Resultado | Estado Final no Banco |
|---|---|---|---|---|
| `CT-CONC-001` [10] | Disputa mesmo console e horário | 10 usuários simultâneos | **PASSOU** | Exatamente 1 reserva (`201`), 9 conflitos (`409`) |
| `CT-CONC-001` [50] | Disputa mesmo console e horário | 50 usuários simultâneos | **PASSOU** | Exatamente 1 reserva (`201`), 49 conflitos (`409`) |
| `CT-CONC-001` [100] | Disputa mesmo console e horário | 100 usuários simultâneos | **PASSOU** | Exatamente 1 reserva (`201`), 99 conflitos (`409`) |
| `CT-CONC-002` | Jogos diferentes no mesmo PS5 físico | 20 usuários simultâneos | **PASSOU** | Exatamente 1 reserva (`201`), exclusão física respeitada |
| `CT-CONC-003` | Confirmações duplicadas de pagamento | 16 threads simultâneas | **PASSOU** | 1 evento `to_status='approved'` em `payment_events` |
| `CT-CONC-004` | Cancelamento e pagamento simultâneos | 2 threads (cancel + notify) | **FALHOU (DEFEITO)** | **`psycopg.errors.DeadlockDetected` (40P01)** em `payments` |
| `CT-CONC-005` | Disputa pela fila | 10 usuários simultâneos | **PASSOU** | Posições em `queue_entries` sem duplicidade |
| `CT-CONC-006` | Repasses financeiros concorrentes | 4 admins (`mark-paid`) | **PASSOU** | Apenas 1 `200`, `owner_payouts.status='paid'` |
| `CT-CONC-007` | Preparação simultânea do console | 10 threads (`ensure_now`) | **PASSOU** | 1 registro `console_preparations.status='ready'` |
| `CT-CONC-008` | Worker concorrente | 8 threads (`worker.tick`) | **PASSOU** | Advisory lock garantiu exatamente 1 `game_session` |
| `CT-CONC-IA` | IA simulada (timeout + 429) | Mock HTTP | **PASSOU** | Sem HTTP 500 e sem consumo externo |

## 2. Evidência do Defeito Comprovado (`CT-CONC-004`)

- **Erro:** `psycopg.errors.DeadlockDetected: deadlock detected`
- **Detalhe:** `Process 20252 waits for ShareLock on transaction 7033; blocked by process 20300... while locking tuple (0,9) in relation "payments"`.
- **Origem:** `backend/app/routers/play.py:227` (`cancel`) -> `backend/app/services/scheduling.py:875` (`release_reservation` executa `update payments set status='cancelled' ...`) colidindo com a confirmação de pagamento que trava `payments` antes de `reservations`.
- **Ação:** Registrado em `CARDS_TRELLO.md` (Card 1). Nenhuma correção aplicada ao produto.
