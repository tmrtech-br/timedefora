# Resultado da execução (07/12/2026, Claude) — ambiente local isolado

Ambiente: PostgreSQL de desenvolvimento (porta 5433, banco descartável `locaplay_perf`), API `main` na 127.0.0.1:8010, 1 worker uvicorn, `RUN_WORKER=false`, no mesmo PC que roda a produção (CPU compartilhada; números são piso conservador). Nada foi enviado ao site em produção.

## Segurança
- `backend/tests/test_security_negative.py`: **10 passaram**.
- Sondas ao vivo: cabeçalhos (`nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Cache-Control: no-store`) presentes; 10 logins errados seguidos → `401` ×10 e depois `429`; `Origin` não permitido → `403`.
- Não validados: CSP/headers do Next.js em execução, TLS/`Secure` em produção, XSS armazenado no navegador (Playwright não executado).

## Carga (rampa 5 → 50 → 200 usuários virtuais, 15 s por estágio)
| Estágio | Throughput | p50 | p95 (por rota) | 5xx / PoolTimeout |
|---|---|---|---|---|
| 5 VUs | ~38 req/s | 14–28 ms | 21–44 ms | 0 / 0 |
| 50 VUs | ~117 req/s | 230–390 ms | 470–650 ms | 0 / 0 |
| 200 VUs | ~116 req/s | 1,0–2,5 s | 1,5–3,2 s | 0 / 0 |
Com heartbeat de agente concorrente (4 workers, 0,2 s): 50 VUs → heartbeat p95 761 ms; 200 VUs → p95 2,6 s; **0 PoolTimeout**.

## Leitura
- BUG-0093 (pool esgotado) **não reproduz** na `main` atual: zero PoolTimeout até 200 VUs, heartbeat sem erro com leituras concorrentes.
- A vazão satura em ~115 req/s com 1 worker (CPU de uma thread Python); acima disso a latência cresce por fila, sem erro. Os alvos do plano (p95 ≤ 300 ms com 50 VUs) **não foram atingidos** neste PC compartilhado; avaliar `--workers 2` somando o efeito nas conexões do pooler (cada worker abre 10 + 2).
- Correção no script `load_test.py`: cada VU criava um cliente HTTP novo carregando certificados (travava o loop do script por ~10 s no Windows e inflava a latência medida); `verify=False` (somente localhost).

## Pendente
Playwright de desempenho de telas (`frontend/e2e/performance.spec.ts`) não executado: exige `next build/start` local.
