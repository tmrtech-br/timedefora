# Controle de Execução — QA Performance

| Etapa | Data/Hora (BRT) | Alvo | Comando | Resultado |
|---|---|---|---|---|
| Banco isolado | 2026-12-09 23:13 | `127.0.0.1:5439/locaplay_perf_test` | `postgres.exe -D $env:TEMP\locaplay-pgdata-qa-perf -p 5439` | Ativo (PG 18.4) |
| Testes ref. existentes | 2026-12-09 23:20 | `locaplay_perf_test` | `pytest -q tests/test_bug_0093_performance.py tests/test_agent_capacity.py` | 17 passed |
| Seed massa perf | 2026-12-09 23:23 | `locaplay_perf_test` | `python tests/performance/fixtures/seed_perf.py` | 50 users, 12 games, 6 consoles |
| API isolada | 2026-12-09 23:24 | `http://127.0.0.1:8019` | `uvicorn app.main:app --host 127.0.0.1 --port 8019` | PID 19020, 200 OK |
| Carga progressiva | 2026-12-09 23:24–23:29 | `127.0.0.1:8019` | `python tests/performance/load/run_load.py --max-vus 200 --scale 0.15` | Exit 0 (degradação em 100 VUs) |
| Estresse | 2026-12-09 23:30 | `127.0.0.1:8019` | `python tests/performance/stress/run_stress.py --duration 30 --max-vus 500` | Interrompido em `stress_100` (P95=26s) |
| Pico | 2026-12-09 23:31–23:33 | `127.0.0.1:8019` | `python tests/performance/spike/run_spike.py --peak-vus 200 --scale 0.25` | Exit 0 (recuperou em `recovery_10`) |
| Resistência (Soak) | 2026-12-09 23:33–23:36 | `127.0.0.1:8019` | `python tests/performance/soak/run_soak.py --vus 20 --duration-s 180` | Exit 0 (estável) |
| Concorrência crítica | 2026-12-09 23:42–23:44 | `locaplay_perf_test` | `pytest -v -c backend/pytest.ini tests/performance/concurrency/test_concurrency_critical.py` | 10 passed, 1 failed (`CT-CONC-004` deadlock) |
| Agente simulado | 2026-12-09 23:44–23:45 | Local (`aiortc` + `libx264`) | `python tests/performance/agent/test_agent_capacity_sim.py --max-sessions 6 --duration 6 --fps 30` | Exit 0 (1..6 sessões) |
