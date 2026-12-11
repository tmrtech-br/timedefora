# Proposta de Integração Contínua (GitHub Actions) — E2E Playwright (Fase 2)

> **Regra de governança:** Documentação de proposta. `.github/workflows/ci.yml` e `.github/workflows/gate.yml` **não foram alterados**. As suítes E2E **não** devem ser tornadas gate obrigatório bloqueador de merge neste momento (apenas informativas/agendadas e com publicação de artefatos por execução).

## 1. Gatilhos e Cron Corrigido (UTC vs America/Fortaleza)

O GitHub Actions executa `schedule.cron` exclusivamente em **UTC**. Fortaleza (`America/Fortaleza`, BRT) opera em **UTC-3** (sem horário de verão):

- `06:00 America/Fortaleza` = **`0 9 * * *`** em UTC (nunca `0 6 * * *`, que rodaria às 03:00 BRT).
- Execução semanal de desempenho (domingo 07:00 BRT) = **`0 10 * * 0`** em UTC.

| Workflow proposto (não bloqueante) | Gatilho | Escopo e alvo | Bloqueia merge? |
|---|---|---|---|
| **E2E UI-Mock + Guardas (`pull_request`)** | `pull_request` (`main`) com `continue-on-error: true` / sem check obrigatório no branch protection | Guardas (`env-guards.spec.ts`) + fluxos UI-Mock contra `next build && next start` isolado (`127.0.0.1:3018`) | **Não** (relatório + comentário resumo; não altera `gate.yml`) |
| **E2E Integração Real Isolada (`schedule` / `workflow_dispatch`)** | `cron: '0 9 * * *'` (06:00 BRT) e manual | Service container PostgreSQL descartável (`locaplay_e2e_test`), backend Uvicorn isolado (`APP_ENV=test`, `PAYMENT_PROVIDER=simulated`, `EMAIL_PROVIDER=dev`, `RUN_WORKER=false`) e frontend `next start` | **Não** |
| **Smoke Somente Leitura pós-deploy (`workflow_dispatch`)** | Pós-deploy / manual explícito | `e2e/smoke/public-smoke.spec.ts` apenas `GET` públicos com opt-in dedicado | **Não** |

## 2. Isolamento Obrigatório de Backend, Banco e Variáveis

Todo job E2E real no CI deve rodar em **ambiente descartável próprio do job**, atendendo aos guardas fail-closed de `frontend/e2e/helpers/env.ts`:

```yaml
services:
  postgres:
    image: postgres:16
    env:
      POSTGRES_PASSWORD: qa_ephemeral_password # apenas container descartável do job
      POSTGRES_DB: locaplay_e2e_test
    ports: ["5438:5432"]
    options: --health-cmd "pg_isready -U postgres" --health-interval 5s --health-retries 10
env:
  APP_ENV: test
  DATABASE_URL: postgresql://postgres:qa_ephemeral_password@127.0.0.1:5438/locaplay_e2e_test
  E2E_DATABASE_URL: postgresql://postgres:qa_ephemeral_password@127.0.0.1:5438/locaplay_e2e_test
  PAYMENT_PROVIDER: simulated
  EMAIL_PROVIDER: dev
  RUN_WORKER: "false"
  FRONTEND_URL: http://127.0.0.1:3018
  API_PUBLIC_URL: http://127.0.0.1:8018
  CORS_ORIGINS: http://127.0.0.1:3018
  E2E_BASE_URL: http://127.0.0.1:3018
  E2E_API_URL: http://127.0.0.1:8018
  E2E_QA_OPT_IN: "1"
  E2E_ALLOW_WRITE: "1"
  E2E_RUN_ID: gh-${{ github.run_id }}-${{ github.run_attempt }}
  PGTZ: America/Fortaleza
```

- Verificar explicitamente `/health` (`env: 'test'`, `email_provider: 'dev'`, provedor simulado e zero consoles reais) e comprovar vínculo ativo API↔DB via sonda (`verifyBackendDatabaseBinding` em `helpers/env.ts` / `qaBackend.ts`) antes de liberar escrita.
- Nota: sem `E2E_QA_OPT_IN=1` e `E2E_ALLOW_WRITE=1`, as suítes de escrita falham por padrão com `SafetyError` (comportamento intencional para nunca mascarar ausência de isolamento como `skip`/verde).
- Em `frontend/package.json`, `npm run e2e` usa `--project=chromium` e `playwright.config.ts` usa `baseURL` padrão `http://127.0.0.1:3018` + `E2E_RUN_ID`.
- Bloquear proxies (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`) e variáveis de credencial real (`MP_ACCESS_TOKEN`, `GOOGLE_CLIENT_SECRET`, `RESEND_API_KEY`, `CONSOLE_AGENT_TOKEN`) no job.
- Em Playwright, `installExternalNetworkGuard` aborta qualquer requisição fora de `127.0.0.1`/`localhost` e `safeLocalFetch` rejeita redirects `3xx`.

## 3. Relatórios por Execução e Sanitização de Evidências

`frontend/playwright.config.ts` já suporta `E2E_RUN_ID` para isolar saídas por execução sem sobrescrita entre runs concorrentes:
- HTML: `frontend/playwright-report/${E2E_RUN_ID}/`
- JSON: `frontend/test-results/${E2E_RUN_ID}/results.json`
- JUnit: `frontend/test-results/${E2E_RUN_ID}/junit.xml`
- Artefatos (screenshots, vídeos, traces somente em falha): `frontend/test-results/${E2E_RUN_ID}/artifacts/`

Regras de sanitização antes do `actions/upload-artifact@v4` (`retention-days: 14`, `if: always()`):
- Remover/mascarar cookies de sessão (`lp_session`, `lp_csrf`), cabeçalhos `Authorization`, `x-csrf-token`, tokens de agente, `APP_SECRET_KEY`, HMAC e quaisquer URLs com credenciais (`redactUrlSecrets` / `sanitizeText` em `helpers/env.ts`).
- Executar passo de limpeza/verificação regex nos arquivos JSON/JUnit/logs antes do upload para falhar/mascarar se houver padrão de segredo real.
- Nunca gravar usuários, e-mails, IPs ou dumps de bancos não descartáveis em artefatos.
