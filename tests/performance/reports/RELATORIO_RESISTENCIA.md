# Relatório de Teste de Resistência (`Soak Testing`)

**Alvo:** `http://127.0.0.1:8019`  
**Commit:** `0eb32f3`  
**Comando:** `python tests/performance/soak/run_soak.py --base-url http://127.0.0.1:8019 --vus 20 --duration-s 180 --target-pid 19020`  
**Gráficos:** [soak_latency.svg](file:///E:/LocadoraOnline/_worktrees/AGY-QA-PERFORMANCE/tests/performance/reports/soak_latency.svg) | [soak_throughput.svg](file:///E:/LocadoraOnline/_worktrees/AGY-QA-PERFORMANCE/tests/performance/reports/soak_throughput.svg)

## 1. Resultados por Janela (20 VUs Sustentados)

| Janela | Duração | Req. | RPS | P50 (ms) | P95 (ms) | P99 (ms) | Erros | CPU Méd/Pico | RAM RSS (MB) | Conexões DB Pico |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `soak_window_1` | 60,43s | 2.503 | 41,42 | 21,94 | 73,92 | 197,20 | 0,0% | 49,46% / 58,4% | 93,96 → 95,23 | 12 |
| `soak_window_2` | 61,80s | 2.532 | 40,97 | 21,36 | 62,76 | 167,49 | 0,0% | 48,47% / 55,7% | 95,23 → 96,30 | 11 |
| `soak_window_3` | 61,79s | 2.498 | 40,43 | 21,67 | 68,37 | 285,81 | 0,0% | 49,74% / 62,6% | 96,30 → 97,77 | 11 |

## 2. Análise de Estabilidade

- **Latência e vazão:** Estáveis nas 3 janelas (~40,4–41,4 RPS, P50 ~21,6 ms, P95 ~68 ms, 0% erros, 0 deadlocks).
- **Memória RSS (Uvicorn):** Pequena elevação de +3,81 MB em 180s (93,96 → 97,77 MB). Não caracteriza vazamento grave em 3 min, mas exige validação estendida.
- **Limitação / Próximo passo:** Nesta sessão foi executada a janela de validação de 3 minutos (180s). Para validação de vazamentos lentos em produção/QA estendido, executar `--duration-s 1800` (30 min) a `14400` (4h) com o mesmo comando.
