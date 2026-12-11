# Relatório de Teste de Carga (`Load Testing`)

**Alvo:** `http://127.0.0.1:8019` (Uvicorn 1 processo + worker embutido + PostgreSQL 18.4 `127.0.0.1:5439/locaplay_perf_test`)  
**Commit:** `0eb32f3`  
**Escala aplicada:** `0.15` (`run_load.py --max-vus 200 --scale 0.15`, total ~5m36s)  
**Gráficos:** [load_latency.svg](file:///E:/LocadoraOnline/_worktrees/AGY-QA-PERFORMANCE/tests/performance/reports/load_latency.svg) | [load_throughput.svg](file:///E:/LocadoraOnline/_worktrees/AGY-QA-PERFORMANCE/tests/performance/reports/load_throughput.svg)

## 1. Resumo por Patamar

| Patamar | VUs | Duração | Req. | RPS | P50 (ms) | P90 (ms) | P95 (ms) | P99 (ms) | Máx (ms) | Erros | CPU Méd/Pico | RAM RSS (MB) | Conexões DB Pico |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `baseline` | 1 | 19,53s | 59 | 3,02 | 22,28 | 95,36 | 190,72 | 430,90 | 634,95 | 0,0% | 62,2% / 75,5% | 82,6 → 83,9 | 5 |
| `aquecimento` | 10 | 28,78s | 704 | 24,47 | 25,83 | 49,26 | 90,15 | 1.518,49 | 3.701,36 | 0,0% | 63,6% / 82,1% | 83,9 → 87,5 | 10 |
| `carga_inicial` | 25 | 45,48s | 2.621 | 57,64 | 32,75 | 87,78 | 119,75 | 424,88 | 8.193,42 | 0,0% | 69,9% / 90,7% | 87,5 → 91,1 | 12 |
| `carga_moderada` | 50 | 46,97s | 3.645 | 77,60 | 88,98 | 249,05 | 323,36 | 4.464,41 | 14.074,15 | 0,0% | 74,5% / 85,9% | 91,1 → 95,4 | 12 |
| `carga_elevada` | 100 | 91,80s | 8.223 | 89,58 | 388,41 | 633,36 | **725,52** | **6.300,92** | 28.242,39 | 0,0% | 78,3% / 88,0% | 95,4 → 102,6 | 12 |
| `carga_avancada` | 200 | 91,28s | 4.545 | **49,79** | 1.124,67 | 1.718,32 | **2.060,09** | **44.594,82** | 56.184,84 | 0,0% | 77,4% / 85,8% | 102,7 → 115,9 | 12 |

## 2. Latência por Endpoint (Patamares Críticos)

| Endpoint | 25 VUs P95 / P99 (ms) | 100 VUs P95 / P99 (ms) | 200 VUs P95 / P99 (ms) |
|---|---:|---:|---:|
| `GET /catalog/home` | 149,50 / 1.682,47 | 721,02 / 2.623,44 | 1.583,71 / 46.044,99 |
| `GET /catalog/games` | 123,59 / 333,42 | 631,96 / 2.364,44 | 1.329,35 / 48.170,41 |
| `GET /catalog/games/{slug}` | 132,35 / 262,61 | 714,08 / 9.394,43 | 1.549,83 / 43.920,67 |
| `GET /catalog/games/{slug}/quote` | 149,27 / 1.486,67 | 650,62 / 3.407,95 | 1.251,54 / 33.763,26 |
| `GET /catalog/filters` | 95,39 / 3.023,31 | 575,35 / 2.168,39 | 1.257,12 / 41.528,48 |
| `GET /me/reservations` | 101,50 / 118,44 | 850,99 / 14.763,19 | 3.930,99 / 35.858,26 |
| `GET /me/queues` | 94,65 / 118,39 | 885,37 / 6.778,51 | 12.687,32 / 46.493,53 |
| `GET /me` | 75,97 / 134,69 | 772,16 / 6.867,13 | 1.955,74 / 42.055,35 |
| `GET /ai/status` | 102,66 / 147,69 | 795,34 / 930,49 | 2.131,26 / 44.369,61 |
| `GET /net/ping` | 52,29 / 3.121,98 | 415,96 / 7.846,74 | 832,53 / 32.145,79 |
| `POST /agents/heartbeat` | 126,88 / 251,79 | 718,35 / 1.024,58 | 1.156,56 / 1.175,40 |

## 3. Conclusões do Teste de Carga

- **Maior carga dentro da meta P95 <= 500 ms:** **50 VUs** (P95 = 323,36 ms, 77,60 RPS, 0% erros), porém já com P99 elevado (4.464 ms) por fila no pool de 12 conexões.
- **Maior carga estável sem degradação de P99:** **25 VUs** (P95 = 119,75 ms, P99 = 424,88 ms, 57,64 RPS).
- **Ponto de saturação:** Entre **50 e 100 VUs** o pool do banco (`10+2`) atinge 100% de ocupação; em **200 VUs** ocorre **colapso de vazão** (cai de 89,58 RPS para 49,79 RPS) e P99 salta para 44,6 segundos.
