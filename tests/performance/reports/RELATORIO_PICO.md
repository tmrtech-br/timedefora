# Relatório de Teste de Pico (`Spike Testing`)

**Alvo:** `http://127.0.0.1:8019`  
**Commit:** `0eb32f3`  
**Comando:** `python tests/performance/spike/run_spike.py --base-url http://127.0.0.1:8019 --peak-vus 200 --scale 0.25 --target-pid 19020`  
**Gráficos:** [spike_latency.svg](file:///E:/LocadoraOnline/_worktrees/AGY-QA-PERFORMANCE/tests/performance/reports/spike_latency.svg) | [spike_throughput.svg](file:///E:/LocadoraOnline/_worktrees/AGY-QA-PERFORMANCE/tests/performance/reports/spike_throughput.svg)

## 1. Resultados por Fase

| Fase | VUs | Duração | Req. | RPS | P50 (ms) | P95 (ms) | P99 (ms) | Erros / Timeouts | CPU Méd | RAM RSS (MB) | DB Pico |
|---|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|
| `pre_spike_10` | 10 | 32,01s | 1.168 | 36,49 | 21,15 | 62,12 | 188,38 | 0,0% (0) | 48,89% | 121,7 → 121,5 | 12 |
| `spike_100` | 100 | 46,16s | 2.254 | 48,83 | 607,39 | 999,61 | 21.071,50 | **1,73%** (39 timeouts) | 70,20% | 121,5 → 108,5 | 12 |
| `spike_200` | 200 | 58,25s | 109 | **1,87** | 41.921,93 | **54.445,81** | 55.663,11 | **13,761%** (15 timeouts) | 45,50% | 108,8 → 109,7 | 12 |
| `recovery_10` | 10 | 30,25s | 1.177 | **38,91** | **20,97** | **65,65** | **144,65** | **0,0%** (0) | 47,91% | 107,2 → 106,5 | 12 |

## 2. Análise de Absorção e Recuperação

- **10 → 100 VUs:** Absorveu 2.254 requisições com 48,83 RPS, porém apresentou **1,73% de timeouts (39)** e P99 de 21 segundos.
- **100 → 200 VUs:** Saturação severa; apenas 109 requisições concluídas (1,87 RPS) com **13,761% de timeouts** e latência P95 de 54,4 segundos.
- **Recuperação (`recovery_10`):** Ao retornar para 10 VUs, o servidor **recuperou-se totalmente** dentro da janela de 30s (38,91 RPS, P50 = 20,97 ms, P95 = 65,65 ms, 0% erros, 0 deadlocks, RSS estável em 106,5 MB).
