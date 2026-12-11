# Controle de Automação QA — Time de Fora (LocaPlay)

- **Worktree:** `E:\LocadoraOnline\_worktrees\AGY-QA-AUTOMACAO`
- **Branch:** `fase5/googleai-qa-automacao`
- **Base:** `0eb32f3`
- **Última atualização:** 2026-12-11
- **Ambiente isolado externo:**
  - PostgreSQL 18 descartável: `127.0.0.1:5438` / `locaplay_e2e_test` (`LocadoraOnline-qa\pgdata`)
  - Venv Python 3.13 isolada fora do repo: `%LOCALAPPDATA%\LocadoraOnline-qa\venv313`
  - API Uvicorn isolada (`APP_ENV=test`, `PAYMENT_PROVIDER=simulated`, `EMAIL_PROVIDER=dev`, `RUN_WORKER=false`): `http://127.0.0.1:8018`
  - Frontend Next.js (`next start`): `http://127.0.0.1:3018`

## Estado por item do Card #260

| Item | Escopo / Arquivos | Commit | Último resultado observado | Situação |
|---|---|---|---|---|
| **1. Guardas `env.ts`** | `e2e/helpers/env.ts`, `e2e/fixtures/mockApi.ts`, `e2e/seguranca/env-guards.spec.ts` | `ac09910` | `5/5 passed` (Chromium, 1,8s após ajuste de `playwright.config.ts`) | Concluído |
| **2. `AUD-0017` + `#255`** | `e2e/helpers/qa_db_helper.py`, `e2e/helpers/qaBackend.ts`, `e2e/proprietario/aud0017-hours.spec.ts` | `0404485` | `1/1 passed` (2,6s) + unit/integ backend e diagnóstico `ArgsKwargs` | Concluído |
| **3. `AUD-0003` + `#257`** | `e2e/proprietario/aud0003-payouts.spec.ts` (+ helpers) | `1cc7e04` | `4 passed, 1 failed` (42,8s): `CT-05` expõe bug real de estorno parcial sem atualizar `owner_settlements` | Concluído (aguarda fix produto no card/AUD-0003) |
| **4. `MEL-0012`** | `e2e/ps5/mel0012-bug0056-session-media.spec.ts` | `4c6772c` | `3/3 passed` (22,0s) | Concluído |
| **5. `BUG-0056` + `#256`** | `e2e/ps5/bug0056-session-media.spec.ts`, `frontend/package.json` | `098365b` | `8/8 passed` (29,9s) | Concluído |
| **6. Revisão mocks/reais** | `mel0045`, `mel0123`, `avatar-upload`, `auth-flows`, `booking-queue-cancel`, `checkout-simulated`, `ai-support-security`, `security-suite`, helpers | `20b36cf` | `21/21 passed` (52,8s) + re-run `avatar-upload` `2/2 passed` (7,6s) | Concluído |
| **7. Desempenho (`BUG-0093`)** | `e2e/helpers/perf.ts`, `e2e/desempenho/bug0093-perf.spec.ts` | `b3e5346` | `1 passed` (`CT-02` `/entrar`), `3 failed` (`CT-01` por `2x..4x GET /api/features`); `mel0125` `11/11 passed` (Chromium) | Concluído (defeito `GET /api/features` registrado) |
| **8. CI + 4 docs QA** | `frontend/playwright.config.ts`, `docs/qa/*` | commit atual | `npm run lint` OK + `env-guards` `5/5 passed` + documentação e matriz atualizadas | Concluído |

## Regras operacionais respeitadas

- Sem alteração de código de produto (`backend/app/`, `frontend/src/`, `agent/`), sem novas dependências no projeto, sem alteração em `.github/workflows/`.
- Sem acesso ao Trello, sem push/merge/deploy, sem alteração em `E:\LocadoraOnline\locaplay`.
- Sem execução de regressivo após instrução do owner (apenas testes diretamente afetados por cada item).
