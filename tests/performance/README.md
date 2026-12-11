# Suíte de Performance, Concorrência e Capacidade — LocaPlay

## Estrutura

```text
tests/performance/
  config/settings.py           # Configurações, limites e critérios de parada
  fixtures/seed_perf.py        # Seed isolado em banco local de teste
  helpers/
    safety.py                  # Bloqueio obrigatório contra produção/URLs externas
    metrics.py                 # Percentis (p50/p90/p95/p99), RPS, erros vs negócio
    db_monitor.py              # Coleta de pg_stat_activity, pg_locks, pg_stat_database
    sys_monitor.py             # Coleta de CPU, RAM, disco, rede e nvidia-smi
    charts.py                  # Geração de gráficos SVG sem dependências externas
    load_engine.py             # Motor assíncrono (asyncio + httpx)
  load/run_load.py             # Teste de carga progressiva (+ k6_load.js opcional)
  stress/run_stress.py         # Teste de estresse até saturação + recuperação
  spike/run_spike.py           # Teste de pico (10 -> 100 -> 200 -> 10 VUs)
  soak/run_soak.py             # Teste de resistência sustentada
  concurrency/test_concurrency_critical.py  # CT-CONC-001 .. CT-CONC-008 + IA
  agent/test_agent_capacity_sim.py          # Capacidade simulada do ConsoleAgent (1..6 sessões)
  reports/                     # JSONs e gráficos SVG gerados
```

## Segurança e Isolamento (Bloqueado por padrão)

Todos os executores bloqueiam por padrão e abortam imediatamente antes de gerar qualquer carga se:
- `PERF_QA_OPT_IN` não for explicitamente `1`.
- `PERF_BASE_URL`, `PERF_FRONTEND_URL`/`FRONTEND_URL` ou `PERF_DATABASE_URL` estiverem ausentes ou não forem estritamente locais (`127.0.0.1`, `localhost`, `::1`, ou DNS resolvendo para IP não loopback).
- `PERF_DATABASE_URL` (ou `DATABASE_URL`) não seguir o padrão descartável estrito (`perf_`/`_perf` ou `test_`/`_test`, sem substrings `prod`/`production`/`staging`/`live`), ou apontar para domínio proibido (`timedefora.com.br`, `*.supabase.co`, `*.pooler.supabase.com`).
- `APP_ENV` (obrigatório; `development`/`test`/`qa`/`local`), `PAYMENT_PROVIDER` (obrigatório: `simulated`) ou `EMAIL_PROVIDER` (obrigatório: `dev`) estiverem ausentes ou inválidos.
- Houver credenciais reais (`MP_ACCESS_TOKEN`, `RESEND_API_KEY`, `SUPABASE_SERVICE_ROLE_KEY`, etc.), variáveis de proxy (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`) ou redirect HTTP (`3xx`).
- O processo alvo na porta configurada não for local/inspecionável (falha fechada em `AccessDenied` ou ausência de listener) ou `/health` não confirmar `status="ok"`, `database=true`, `env != production/staging`, `payment_provider="simulated"` e `email_provider="dev"`.
- A resolução DNS (`getaddrinfo`) é revalidada para loopback antes de cada requisição HTTP real (`transport=None`), mitigando DNS rebinding além da allowlist literal (`127.0.0.1`, `localhost`, `::1`).
- Os limites padrão baixos (`PERF_MAX_VUS=20`, `PERF_MAX_RPS=50`, `PERF_MAX_DURATION_S=120`, `PERF_MAX_REQUESTS=2000`, `PERF_MAX_VU_SECONDS=1200`, `PERF_MAX_COST_BRL=0.0`) forem excedidos (inclusive quando `stages=None`).

## Validação dos guardas (sem gerar carga)

```powershell
pytest -q tests/performance/test_safety_guards.py
```

## Comandos de execução

```powershell
# 1. Preparar banco isolado (porta 5439, banco locaplay_perf_test)
python tests/performance/fixtures/seed_perf.py

# 2. Subir API isolada na porta 8019 (em terminal separado ou background)
# uvicorn app.main:app --host 127.0.0.1 --port 8019

# 3. Teste de carga
python tests/performance/load/run_load.py --base-url http://127.0.0.1:8019 --max-vus 200

# 4. Teste de estresse
python tests/performance/stress/run_stress.py --base-url http://127.0.0.1:8019 --max-vus 500

# 5. Teste de pico
python tests/performance/spike/run_spike.py --base-url http://127.0.0.1:8019 --peak-vus 200

# 6. Teste de resistência (soak)
python tests/performance/soak/run_soak.py --base-url http://127.0.0.1:8019 --vus 30 --duration-s 1800

# 7. Testes críticos de concorrência (CT-CONC-001..008 + IA)
pytest -q tests/performance/concurrency/test_concurrency_critical.py

# 8. Capacidade simulada do agente (1 a 6 sessões PS5 simuladas)
python tests/performance/agent/test_agent_capacity_sim.py --max-sessions 6 --duration 10 --fps 30
```
