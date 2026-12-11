# Plano de Testes de Performance — LocaPlay (`timedefora.com.br`)

**Commit base:** `0eb32f3` (branch `fase5/googleai-qa-performance`, worktree `E:\LocadoraOnline\_worktrees\AGY-QA-PERFORMANCE`)  
**Engenharia:** QA Performance (ambiente isolado local)

## 1. Escopo e Arquitetura Avaliada

- **Backend:** FastAPI + Uvicorn (1 processo, threadpool AnyIO padrão) + `psycopg_pool` (`DB_POOL_MAX_SIZE=10`, `DB_HEARTBEAT_POOL_MAX_SIZE=2`) + Worker embutido (`RUN_WORKER=true`).
- **Banco de Dados:** PostgreSQL 18.4 isolado em `127.0.0.1:5439` (`locaplay_perf_test`, `max_connections=150`, `shared_buffers=256MB`).
- **Agente:** `ConsoleAgent` Python (`consoleagent.video_encoder`, `aiortc` 1.16.0, `PyAV` 18.1.1, `asyncio`).
- **Frontend:** Next.js 15 / React 19 — medição de carga SSR via Playwright **bloqueada** no worktree isolado pela ausência de `node_modules` (restrição de não instalar dependências sem autorização).

## 2. Hardware e Ferramentas Disponíveis

- **Host:** Windows, 8 núcleos lógicos, 16 GiB RAM (~17,0 GB físicos), GPU NVIDIA GeForce GTX 1650 (4096 MiB VRAM).
- **Ferramentas utilizadas:** Python 3.13.5 (`_envs/agent-win313`), `httpx` + `asyncio`, `pytest` 9.2.0, `psutil` 7.2.2, `psycopg` 3.3.9, `aiortc` 1.16.0, `av` 18.1.1, `nvidia-smi` 621.47.
- **Ferramentas ausentes (sem instalação):** `k6` (fornecido script `tests/performance/load/k6_load.js` para execução futura), `docker`, `psql` no PATH padrão (usado binário PostgreSQL 18 local).

## 3. Segurança e Isolamento

Todos os scripts aplicam trava obrigatória em `tests/performance/helpers/safety.py`:
- Bloqueio imediato para qualquer URL contendo `timedefora.com.br`, `supabase.co`, `mercadopago.com`, `resend.com` ou host diferente de `127.0.0.1`/`localhost`.
- Bloqueio para `APP_ENV=production`, `PAYMENT_PROVIDER != simulated`, `EMAIL_PROVIDER != dev` ou banco sem `test`/`perf` no nome.

## 4. Critérios de Aprovação e Interrupção

- **Metas:** P95 <= 500 ms, P99 <= 1.000 ms, erros inesperados < 0,1%, HTTP 500 = 0, reservas/pagamentos/repasses duplicados = 0, CPU/RAM < 80%, deadlocks = 0.
- **Interrupção automática:** taxa de erros inesperados > 10%, P95 geral > 5.000 ms, CPU pico > 95%, RAM pico > 92% ou limite de requisições atingido.
