# Gargalos Identificados e Consolidação Executiva

**Projeto:** `E:\LocadoraOnline\locaplay` (`timedefora.com.br`)  
**Commit testado:** `0eb32f3`  
**Ambiente:** Isolado local (Uvicorn 1 processo + PostgreSQL 18.4 porta `5439`)

## 1. Principais Gargalos Comprovados

1. **Pool de conexões PostgreSQL + consulta de manutenção por requisição (`BUG-0093`):**
   - `DB_POOL_MAX_SIZE=10` (`backend/app/config.py:49`) + `DB_HEARTBEAT_POOL_MAX_SIZE=2` limita o backend a 12 conexões simultâneas.
   - `security_middleware` (`backend/app/main.py:96-97`) chama `_maintenance_status()` no banco antes de quase toda rota, consumindo 2 conexões sequenciais por requisição.
   - Resultado: saturação do pool em **25–50 VUs** (`db_tot_pk=12`), violação da meta P95 <= 500 ms em **100 VUs** (P95 = 725,52 ms) e colapso de vazão em **200 VUs** (89,58 → 49,79 RPS, P99 = 44,6 s).
2. **Deadlock entre cancelamento e confirmação de pagamento (`CT-CONC-004`):**
   - `scheduling.release_reservation` (`backend/app/services/scheduling.py:875`) e a confirmação de pagamento adquirem locks em ordem oposta (`reservations` vs `payments`), causando `psycopg.errors.DeadlockDetected` (`40P01`).
3. **Codificação `libx264` no ConsoleAgent em 5–6 sessões simuladas:**
   - Encode P95 atinge **32,85 ms** em 6 sessões (teto de 33,3 ms @ 30 FPS) e RAM sobe para **2.784 MB**.

---

## 2. Respostas Consolidadas (13 Perguntas Obrigatórias)

1. **Quantos usuários simultâneos foram testados?**  
   Até **200 VUs** no teste de carga e no teste de pico (`10 -> 100 -> 200 -> 10`), **100 VUs** no teste de estresse (interrompido pelo critério P95 > 5.000 ms antes de 200/300/500 VUs) e **100 usuários simultâneos** em concorrência direta (`CT-CONC-001`).
2. **Qual foi a maior carga estável?**  
   **25 VUs** com todas as metas atendidas (P95 = 119,75 ms, P99 = 424,88 ms, 57,64 RPS, 0% erros). Em **50 VUs** a mediana/P95 ainda ficaram abaixo de 500 ms (P95 = 323,36 ms), porém com P99 degradado (4.464 ms).
3. **Em qual patamar começou a degradação?**  
   Saturação do pool de banco iniciou entre **25 e 50 VUs** (`db_peak=12`); degradação de P95 acima da meta (500 ms) ocorreu em **100 VUs** (P95 = 725,52 ms no Load; P95 = 26.086 ms no Stress com `think_ms=100ms`); colapso de vazão ocorreu em **200 VUs**.
4. **Quantas requisições por segundo foram processadas?**  
   Pico de **89,58 RPS** em 100 VUs (carga); **77,60 RPS** em 50 VUs; **57,64 RPS** em 25 VUs; colapso para **49,79 RPS** em 200 VUs (carga) e **1,87 RPS** em `spike_200`.
5. **Qual foi o P95 e P99 por endpoint?**  
   Detalhado em [RELATORIO_CARGA.md](file:///E:/LocadoraOnline/_worktrees/AGY-QA-PERFORMANCE/tests/performance/reports/RELATORIO_CARGA.md) (ex. em 100 VUs: `/catalog/home` P95=721 ms / P99=2.623 ms; `/catalog/games` P95=632 ms / P99=2.364 ms; `/me/reservations` P95=851 ms / P99=14.763 ms; `/me/queues` P95=885 ms / P99=6.779 ms).
6. **Qual componente saturou primeiro?**  
   O **pool de conexões PostgreSQL (`DB_POOL_MAX_SIZE=10` + `2` heartbeat = 12)**, amplificado pela consulta de manutenção em `security_middleware` a cada requisição e pelo threadpool de endpoints síncronos.
7. **Houve perda de integridade dos dados?**  
   **Não** nos 10 testes aprovados de concorrência (`CT-CONC-001`..`003`, `005`..`008`). Porém em **`CT-CONC-004`** ocorreu **deadlock no PostgreSQL** entre cancelamento e pagamento simultâneos.
8. **Houve reservas ou pagamentos duplicados?**  
   **Zero** reservas duplicadas (mesmo sob 100 usuários simultâneos) e **zero** pagamentos/repasses duplicados.
9. **O sistema recuperou-se após a sobrecarga?**  
   **Sim.** No teste de pico, após `spike_200` (P95=54,4 s, 13,76% timeouts), o retorno para 10 VUs (`recovery_10`) restabeleceu **38,91 RPS, P50=20,97 ms, P95=65,65 ms e 0% erros** em menos de 30s.
10. **Qual a capacidade simulada do agente?**  
    Em simulação (`libx264`, 720p @ 30 FPS sintético), manteve folga até **4 sessões** (`enc_p95=20,12 ms`, `RAM=1,32 GB`), degradando em **5 sessões** (`enc_p95=28,56 ms`, 32 quadros >33,3 ms) e atingindo o limite em **6 sessões** (`enc_p95=32,85 ms`, 62 quadros >33,3 ms, `RAM=2,78 GB`). Não comprova 6 PS5 físicos.
11. **Quais cenários não puderam ser executados?**  
    - **Playwright UX sob carga no frontend Next.js:** bloqueado pela ausência de `node_modules` no worktree isolado (restrição de não instalar dependências sem autorização).
    - **Bancada física com 6 PS5 reais:** bloqueada por depender de hardware físico e autorização do Thiago.
    - **Soak estendido (30 min a 4 h):** executado em janela de 3 min (180s); pronto para execução estendida via CLI.
12. **Quais melhorias devem ser encaminhadas ao Claude?**  
    1. Corrigir deadlock em `scheduling.release_reservation` vs confirmação de pagamento (`CT-CONC-004`, Card 1).
    2. Cachear `_maintenance_status` no `security_middleware` e dimensionar `DB_POOL_MAX_SIZE` / workers (`BUG-0093`, Card 2).
    3. Validar `NVENC` em bancada física antes de liberar 5–6 sessões simultâneas no ConsoleAgent (Card 3).
13. **Quais são os comandos para reproduzir os resultados?**  
    Documentados em [README.md](file:///E:/LocadoraOnline/_worktrees/AGY-QA-PERFORMANCE/tests/performance/README.md) e [CONTROLE_EXECUCAO.md](file:///E:/LocadoraOnline/_worktrees/AGY-QA-PERFORMANCE/tests/performance/reports/CONTROLE_EXECUCAO.md).
