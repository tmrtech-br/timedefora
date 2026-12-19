# Suíte de Performance, Concorrência e Capacidade — LocaPlay

## Estrutura

```text
tests/performance/
  config/settings.py           # Configurações, limites e critérios de parada
  fixtures/seed_perf.py        # Seed isolado em banco local de teste
  helpers/
    safety.py                  # Bloqueio obrigatório contra produção/URLs externas
    metrics.py                 # Percentis (p50/p90/p95/p99), RPS, erros vs negócio
    agent_bench.py             # Pacer monotônico, pool de gameplay, filas, probe NVENC e auditoria (Card #264)
    db_monitor.py              # Coleta de pg_stat_activity, pg_locks, pg_stat_database
    sys_monitor.py             # Coleta de CPU, RAM, disco, rede e nvidia-smi
    charts.py                  # Geração de gráficos SVG sem dependências externas
    load_engine.py             # Motor assíncrono (asyncio + httpx + event loop lag)
    soak_analysis.py           # Perfis 30m/2h/4h, orçamento, early-stop, vazamentos e integridade
  load/run_load.py             # Teste de carga progressiva (k6 aut?nomo bloqueado; ver reports/CARD313_REVISAO.md)
  stress/run_stress.py         # Teste de estresse até saturação + recuperação
  spike/run_spike.py           # Teste de pico (10 -> 100 -> 200 -> 10 VUs)
  soak/run_soak.py             # Teste de resistência progressivo (custom ou --profile 30m/2h/4h)
  concurrency/test_concurrency_critical.py  # CT-CONC-001 .. CT-CONC-008 + IA
  agent/test_agent_capacity_sim.py          # Capacidade simulada do ConsoleAgent (libx264 vs NVENC, 30/60 FPS)
  test_agent_capacity_benchmark.py          # Testes unitários/funcionais da metodologia do benchmark do agente
  reports/                     # JSONs separados por perfil e gráficos SVG gerados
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
- Os limites padrão baixos (`PERF_MAX_VUS=20`, `PERF_MAX_RPS=50`, `PERF_MAX_DURATION_S=120`, `PERF_MAX_REQUESTS=2000`, `PERF_MAX_VU_SECONDS=1200`, `PERF_MAX_COST_BRL=0.0`) forem excedidos (inclusive quando `stages=None`). Argumentos CLI (`--max-vus`, `--peak-vus`, `--vus`, `--duration`, `--duration-s`, `--scale`, `--max-rps`) nunca ampliam o teto configurado nem o teto absoluto (`ABSOLUTE_MAX_*`).

## Avaliação de Thresholds e Códigos de Saída

Todos os executores (`load`, `stress`, `spike`, `soak`) avaliam cada estágio e o resultado global via `helpers/metrics.py::evaluate_suite_report`, diferenciando:
- **Metas nominais** (`load`, `soak`, `pre_spike`, `recovery`, `recovery_post_stress`): `P95 <= 500 ms`, `P99 <= 1.000 ms`, `erro inesperado <= 0,1%`, `http_500 = 0`, `delta_deadlocks = 0`.
- **Estresse intencional** (`stress_*`, `spike_peak`): degradação acima das metas nominais é aceita desde que dentro dos limites de parada e com recuperação nominal bem-sucedida ao final.
- **Limites de parada** (`stop_on_saturation` / critérios de abort): `erro inesperado > 10%`, `P95 > 5.000 ms`, `CPU pico > 95%`, `RAM pico > 92%`.

| Código | Status | Significado |
|---|---|---|
| `0` | `passed` | Todos os estágios obrigatórios executados, métricas válidas e metas atendidas (sem falso verde). |
| `1` | `failed` / `invalid_metrics` | Meta nominal violada (P95/P99/erros/`http_500`), estresse acima do limite de parada sem abort, ou métricas/estágios ausentes ou inválidos. |
| `2` | `aborted` | Execução abortada por critério de parada (`aborted_reasons`), interrupção mid-suite ou `interrupted=True`. |
| `3` | `safety_blocked` | Bloqueio por guarda de segurança, falta de `PERF_QA_OPT_IN=1`, argumento CLI inválido ou teto excedido. |
| `130` | `interrupted` | Encerramento manual seguro via `Ctrl+C` (`SIGINT`). |

## Validação dos guardas, executores e benchmark do agente (sem gerar carga externa)

```powershell
pytest -q tests/performance/test_safety_guards.py tests/performance/test_runner_thresholds.py tests/performance/test_soak_analysis.py tests/performance/test_agent_capacity_benchmark.py
```

## Uso em CI (informativo — NÃO é gate de merge)

Os testes de performance **não fazem parte do gate obrigatório** (`.github/workflows/gate.yml` permanece inalterado). O uso recomendado em CI é em dois níveis opcionais:

1. **Verificação rápida offline (PRs / jobs sem infraestrutura):**
   ```powershell
   pytest -q tests/performance/test_safety_guards.py tests/performance/test_runner_thresholds.py
   ```
   Não exige banco, API rodando nem `PERF_QA_OPT_IN=1`; valida isolamento, guardas fail-closed, limites e avaliação com relatórios sintéticos.

2. **Execução opcional contra ambiente local efêmero (manual/nightly com `continue-on-error: true`):**
   - Defina explicitamente `PERF_QA_OPT_IN=1`, `APP_ENV=test`, `HEALTH_PUBLIC_DETAILS=1` (na API; sem ela o `/health` não informa `env` e os guardas bloqueiam), `PAYMENT_PROVIDER=simulated`, `EMAIL_PROVIDER=dev`, `PERF_BASE_URL=http://127.0.0.1:8019`, `PERF_FRONTEND_URL=http://127.0.0.1:3019` e `PERF_DATABASE_URL=postgresql://postgres@127.0.0.1:5439/locaplay_perf_test`.
   - Use os tetos padrão baixos (`20 VUs / 50 RPS / 120s`) para smoke de regressão (`run_load.py`, `run_spike.py`, `run_soak.py` esperando código `0`; em `run_stress.py`, código `2` indica ponto de saturação atingido com segurança e código `3` indica configuração/limite bloqueado).
   - Consulte `evaluation` no JSON gerado (`tests/performance/reports/*_report.json`) para inspecionar o status por estágio e o resultado global.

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

# 8. Capacidade simulada do agente (libx264 vs NVENC, 30/60 FPS, 1..6 sessões, warm-up + repetições)
$env:PERF_QA_OPT_IN="1"; $env:PERF_AGENT_MAX_SESSIONS="6"
python -u tests/performance/agent/test_agent_capacity_sim.py --compare --fps-list 30,60 --max-sessions 6 --duration 10 --warmup 2 --cooldown 1.0 --repeats 2 --bitrate-kbps 4000
```
