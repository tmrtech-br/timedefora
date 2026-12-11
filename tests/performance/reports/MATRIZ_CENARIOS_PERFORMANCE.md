# Matriz de Cenários de Performance e Concorrência

| ID | Categoria | Cenário / Fluxo | Ferramenta | Status | Evidência |
|---|---|---|---|---|---|
| PERF-LOAD-01..06 | Carga | Progressão 1, 10, 25, 50, 100 e 200 VUs (público, autenticado, favoritos, heartbeat) | `run_load.py` | Executado (escala 0.15) | `load_report.json` |
| PERF-STRESS-01 | Estresse | Rampa 100 -> 200 -> 300 -> 500 VUs + recuperação | `run_stress.py` | Interrompido em 100 VUs (P95=26s) | `stress_report.json` |
| PERF-SPIKE-01 | Pico | 10 -> 100 -> 200 -> 10 VUs | `run_spike.py` | Executado (escala 0.25) | `spike_report.json` |
| PERF-SOAK-01 | Resistência | 20 VUs sustentados em 3 janelas (180s) | `run_soak.py` | Executado (estável; 30m+ pendente) | `soak_report.json` |
| CT-CONC-001 | Concorrência | Disputa mesmo console (10, 50 e 100 usuários) | `pytest` | PASSOU (3/3) | `test_concurrency_critical.py` |
| CT-CONC-002 | Concorrência | Jogos diferentes no mesmo console físico (20 usuários) | `pytest` | PASSOU | `test_concurrency_critical.py` |
| CT-CONC-003 | Concorrência | Confirmações simultâneas do mesmo pagamento (16 threads) | `pytest` | PASSOU | `test_concurrency_critical.py` |
| CT-CONC-004 | Concorrência | Cancelamento e confirmação de pagamento simultâneos | `pytest` | **FALHOU (Deadlock 40P01)** | `test_concurrency_critical.py` |
| CT-CONC-005 | Concorrência | Disputa pela fila (10 usuários simultâneos) | `pytest` | PASSOU | `test_concurrency_critical.py` |
| CT-CONC-006 | Concorrência | Repasses financeiros (`mark-paid` concorrente) | `pytest` | PASSOU | `test_concurrency_critical.py` |
| CT-CONC-007 | Concorrência | Preparação simultânea do mesmo console (10 threads) | `pytest` | PASSOU | `test_concurrency_critical.py` |
| CT-CONC-008 | Concorrência | Worker concorrente (8 threads, advisory lock) | `pytest` | PASSOU | `test_concurrency_critical.py` |
| CT-CONC-IA | Concorrência | IA simulada (timeout/429 sem 500 e sem custo) | `pytest` | PASSOU | `test_concurrency_critical.py` |
| AGENT-SIM-01..06 | Agente/WebRTC | 1 a 6 sessões PS5 simuladas (H264 libx264 + aiortc) | `test_agent_capacity_sim.py` | Executado | `agent_capacity_report.json` |
| FE-UX-LOAD | Frontend | TTFB/LCP/DOMContentLoaded sob carga no Next.js | Playwright | **BLOQUEADO** (sem `node_modules`) | — |
| AGENT-PHYS-06 | Agente Físico | Bancada física com 6 PS5 reais + Chiaki/HDMI | Bancada física | **BLOQUEADO** (sem autorização/hardware) | — |
