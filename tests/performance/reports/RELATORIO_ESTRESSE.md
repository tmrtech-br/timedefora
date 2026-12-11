# Relatório de Teste de Estresse (`Stress Testing`)

**Alvo:** `http://127.0.0.1:8019`  
**Commit:** `0eb32f3`  
**Comando:** `python tests/performance/stress/run_stress.py --base-url http://127.0.0.1:8019 --duration 30 --max-vus 500 --target-pid 19020`  
**Gráficos:** [stress_latency.svg](file:///E:/LocadoraOnline/_worktrees/AGY-QA-PERFORMANCE/tests/performance/reports/stress_latency.svg) | [stress_throughput.svg](file:///E:/LocadoraOnline/_worktrees/AGY-QA-PERFORMANCE/tests/performance/reports/stress_throughput.svg)

## 1. Resultados Observados

| Patamar | VUs | Think Time | Duração | Req. | RPS | P50 (ms) | P95 (ms) | P99 (ms) | Máx (ms) | Erros | DB Pico |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `stress_100` | 100 | 100 ms | 30,57s | 217 | 7,10 | 670,84 | **26.086,11** | **28.633,15** | 29.022,41 | 0,0% | 12/12 |

## 2. Interrupção Automática

- O executor interrompeu a progressão antes de 200, 300 e 500 VUs pelo critério de parada:
  `P95 geral 26086.11ms > 5000.0ms` (saída `exit code 2` -> `1` no wrapper).
- **Diagnóstico:** Com `think_ms=100ms` (taxa de chegada ~3x maior que no teste de carga), 100 VUs saturaram imediatamente o pool de 10 conexões + threadpool do Uvicorn, levando a fila de espera interna a 26–29 segundos.
- **Recuperação:** Validada imediatamente após no teste de pico (`recovery_10`: 38,91 RPS, P50 = 20,97 ms, 0% erros).
