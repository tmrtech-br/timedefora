# Relatório Final de Automação QA — Fase 2 (Card #260)

- **Data:** 2026-12-11
- **Worktree:** `E:\LocadoraOnline\_worktrees\AGY-QA-AUTOMACAO` (branch `fase5/googleai-qa-automacao`, base `0eb32f3`)
- **Observação Trello:** O executor Antigravity não acessou o Trello conforme regra do card. Comentários prontos para colagem por card constam na Seção 6.
- **Infraestrutura isolada utilizada:**
  - PostgreSQL 18 descartável local em `127.0.0.1:5438` (`locaplay_e2e_test`, fora do repositório em `%LOCALAPPDATA%\LocadoraOnline-qa\pgdata`)
  - Venv Python 3.13.5 isolada externa (`%LOCALAPPDATA%\LocadoraOnline-qa\venv313`, sem alterar dependências do repositório)
  - Backend Uvicorn `127.0.0.1:8018` (`APP_ENV=test`, `PAYMENT_PROVIDER=simulated`, `EMAIL_PROVIDER=dev`, `RUN_WORKER=false`)
  - Frontend `next start` `127.0.0.1:3018`
  - **Nota de segurança:** `http://127.0.0.1:8000/health` no ambiente local retornou `env: "staging"` / `email_provider: "smtp"` e foi corretamente bloqueado pelos guardas fail-closed para escrita.

## 1. Resumo Executivo

Os falsos positivos identificados na Fase 1 foram corrigidos com separação explícita entre cenários `[UI-MOCK]` e integração `[REAL]` (API real + PostgreSQL descartável + pagamentos simulados + worker real), guardas fail-closed em `helpers/env.ts`, desacoplamento entre `BUG-0056` e Card `#256`, endurecimento de contratos em `AUD-0017`, `AUD-0003`, `MEL-0012`, `MEL-0045`, `MEL-0123`, `PERFIL`, `AUTH`, `RESERVAS`, `CHECKOUT`, `IA`, `SEGURANCA` e revisão de desempenho (`BUG-0093`).

- **Não declaramos aprovado o que falhou ou não foi exercitado:**
  - `AUD-0003 [CT-05][REAL]` falhou ao expor um **bug real de produto** (estorno parcial direto não abate `owner_settlements`).
  - `BUG-0093 [CT-01]` falhou nas 3 rotas (`/`, `/jogos`, `/como-funciona`) ao expor o **bug real de produto** de múltiplas chamadas simultâneas a `GET /api/features`.
  - Testes em **PS5 físico** (vídeo/áudio HDMI real, DualSense físico, Wi-Fi/cabo reais) **não foram executados** por ausência de hardware no runner (**PS4 fora de escopo**).

## 2. Resultados Separados por Categoria (Aprovados / Defeitos Reais / Bloqueios de Guarda e Hardware)

> **Importante sobre execução sem opt-in (`SafetyError` ≠ falha falsa):** Por design fail-closed (`helpers/env.ts`), sem `E2E_QA_OPT_IN=1`, `E2E_ALLOW_WRITE=1`, `E2E_API_URL` isolada e `E2E_DATABASE_URL` descartável com vínculo comprovado via sonda, as suítes de escrita/mutação **falham imediatamente com `SafetyError`** em vez de `skip`. Assim, `npm run test:e2e:prioridade` e `npm run test:e2e:qa` ficam vermelhos por padrão sem opt-in (além dos testes com defeito real abaixo), e só `env-guards.spec.ts` / leitura pública executam sem ambiente isolado.
> **Aviso sobre scripts/config:** `frontend/package.json` (`e2e` com `--project=chromium`) e `frontend/playwright.config.ts` (`baseURL` padrão `http://127.0.0.1:3018`, projeto `webkit` e reporters HTML/JSON/JUnit via `E2E_RUN_ID`) alteram o comportamento padrão anterior (`localhost:3000`).

### 2.1 Executados e Aprovados

| Suíte / Comando | Resultado observado | Observação exata |
|---|---|---|
| `npm run lint` (`tsc --noEmit`) | **Passou (0 erros)** | Executado após ajustes finais da revisão. (Em `--strict` avulso, apenas arquivos pré-existentes fora do escopo `e2e/maintenance-review.spec.ts` e `e2e/owner-registration-ps5.spec.ts` têm erros TS). |
| `e2e/seguranca/env-guards.spec.ts` | **6/6 aprovados** | Offline sem opt-in; valida fail-closed, allowlist, `/health`, DB, vínculo API↔DB via sonda e helper Python `?host=/?hostaddr=/?service=`. |
| `e2e/proprietario/aud0017-hours.spec.ts` | **1/1 aprovado** | API `8018` + DB `5438` com sonda ativa API↔DB aprovada; controle positivo `200`, `422` estrito nos 5 formatos + `closes_at` + inversão. |
| `e2e/ps5/mel0012-bug0056-session-media.spec.ts` | **3/3 aprovados** (22,0s) | `srcObject=null`, peers fechados, zero comandos, blur/backpressure, token input revogado, `403`/`401`, `video_generation` race, `profile_name_unique`. |
| `e2e/ps5/bug0056-session-media.spec.ts` | **8/8 aprovados** (29,9s) | `BUG-0056 CT-01..05` (primeiro quadro, falha mídia, queda/reconexão, reinício agente, LAN/PSN) + `CARD-256 CT-01..03` (encerramento voluntário sem estorno/remarcação). |
| Etapa 6 (8 specs: `mel0045`, `mel0123`, `avatar-upload`, `auth-flows`, `booking-queue-cancel`, `checkout-simulated`, `ai-support-security`, `security-suite`) | **21/21 aprovados** (52,8s) + re-run `avatar-upload` **2/2** (7,6s) | Fluxos `[UI-MOCK]` e `[REAL]`. |
| `e2e/responsividade/mel0125-layout-matrix.spec.ts` (Chromium, `3018`) | **11/11 aprovados** (22,8s) | WebKit não re-executado nesta Fase 2. |
| Backend direcionado (`unit_tests/{aud0017,title_catalog,title_suggestions}` + `agent/tests/test_screen_guard`) | **75/75 aprovados** (22,63s) | Em `venv313`. |
| Backend integração direcionada (`tests/{title_catalog,repasses,player_video_ready,profile_guard_f3b}`) | **62/62 aprovados** (102,21s) | Em `venv313` + banco `5438`. |

### 2.2 Reprovados por Defeito Real de Produto (mantidos vermelhos intencionalmente)

| Spec / Cenário | Resultado observado | Defeito comprovado |
|---|---|---|
| `e2e/proprietario/aud0003-payouts.spec.ts` | **4 aprovados, 1 reprovado** (`CT-05`, 42,8s) | Estorno parcial R$10 mantém `owner_settlements.owner_cents=2000` (esperado `1000`). |
| `e2e/admin/admin-incidents-validation.spec.ts` | **1 reprovado** (`CT-01` controle negativo, 5,6s) | Controle positivo `kind='other'` retorna `201`; `kind` inválido retorna **`HTTP 500 internal_error`** em vez de `422`. |
| `e2e/desempenho/bug0093-perf.spec.ts` (`127.0.0.1:3018`) | **1 aprovado (`CT-02` `/entrar`: 0x React #418), 3 reprovados (`CT-01`)** (42,2s) | Duplicação real **`4x`, `3x`, `2x GET /api/features`** em `/`, `/jogos` e `/como-funciona`. |

### 2.3 Bloqueios por Guarda / Ambiente / Hardware (não são aprovação)

- **Execução sem opt-in ou com DB/API divergentes:** bloqueada por `SafetyError` (inclui proteção Python contra `?host=`, `?hostaddr=`, `?service=`, `PGHOST*`, `PGSERVICE*` e prova ativa de vínculo API↔DB).
- **PS5 físico (HDMI/áudio/DualSense/Wi-Fi vs cabo real):** não exercitado por falta de console físico (**PS4 fora de escopo**).
- **Lote único de `backend/unit_tests` no Windows:** travou em ~59% (`task-177`), contornado via execuções direcionadas por módulo.

## 3. Defeitos de Produto e Achados Reais Registrados

1. **[ALTA][AUD-0003] Estorno parcial direto não recalcula `owner_settlements` (`CT-05` falhou)**
   - **Evidência:** `POST /admin/payments/{pid}/refund` com `amount_cents=1000` (sobre R$20 pagos) conclui `refunds.status='completed'`, mas `owner_settlements.owner_cents` permanece `2000` (esperado `1000`).
   - **Causa raiz verificada no código:** `backend/app/services/payments.py:_finish_refund` (L252–270) não invoca `owner_settlements.refresh`, e `backend/app/services/owner_settlements.py:refresh` (L27–29) calcula `base = reservation['total_cents']` sem deduzir estornos concluídos na tabela `refunds`.
2. **[MÉDIA][API Admin Incidentes] `POST /admin/incidents` retorna HTTP `500` em `kind` inválido (`CT-01` reprodutor)**
   - **Evidência:** `frontend/e2e/admin/admin-incidents-validation.spec.ts`: controle positivo (`kind='other'`) retorna `201`; enviar `kind='kind_inexistente_qa'` retorna `HTTP 500 {"code":"internal_error"}` (`backend/app/routers/admin.py:2159-2163` `IncidentIn.kind: str = 'other'` sem `Literal`, estourando CHECK de `migrations/004_agenda_e_comercial.sql:181` no `INSERT` em `admin.py:2298`).
3. **[MÉDIA][BUG-0093 / Frontend] Múltiplas chamadas simultâneas a `GET /api/features` ao carregar páginas públicas (`CT-01` falhou)**
   - **Evidência no stack isolado `127.0.0.1:3018`:** `4x GET /api/features` em `/`, `3x GET /api/features` em `/jogos` e `2x GET /api/features` em `/como-funciona`.
   - **Causa raiz verificada no código:** `useFeatures()` (`frontend/src/lib/features.ts:15-16`) chama `useApi('/features', 60000)` sem cache/deduplicação compartilhada (`frontend/src/lib/hooks.ts:11-78`) em cada componente montado (`Sidebar` e `Footer` em `AppShell.tsx:83,132`, `HomePage` em `page.tsx:24`, `GameCard`, `HeroCarousel`).
4. **[INFO][BUG-0093 / Prontidão Home & `React #418` em `/entrar`]**
   - **Home `h1` vs `load`:** em `frontend/src/app/page.tsx:50-53`, o único `<h1>` reside em `<HeroCarousel>`, que só monta após resposta de `GET /api/catalog/home` (enquanto `<Skeleton>` e `<h2>` já renderizam no SSR). Quando `/catalog/home` esteve lento no servidor local anterior (`:3000`), `main_med` foi `7909 ms` vs `load=204 ms`; no backend isolado rápido (`8018`), `shell_med` ficou em `329 ms` (warm `114 ms`) e `h1` em `411 ms` (warm `237 ms`). Não assumimos métricas de produção.
   - **`React #418` em `/entrar`:** o erro `Args[]=HTML` reportado anteriormente em `:3000` **não se reproduziu** no build `next start` isolado `127.0.0.1:3018` nas URLs `/entrar`, `/entrar?erro=google_cancelado` e `/entrar?proximo=%2Fjogos` (`0` erros de console e `0` pageerrors em `[BUG-0093][CT-02]`).
5. **[AMBIENTE][#255 / `ArgsKwargs` Python]**
   - Testado `TypeAdapter(fn).validate_python(ArgsKwargs(...))` e suítes Pydantic/FastAPI:
   - Python 3.14 global (`3.14.2`, `fastapi 0.136.3`, `pydantic 2.13.4`, `pydantic_core 2.46.4`): `test_title_catalog.py` puro passa (`13/13`), sem erro de `ArgsKwargs`, mas coleta de suítes DB/auth falha por ausência de `psycopg`/`argon2` no Python global.
   - Python 3.13 global: sem `pytest` e `psycopg`.
   - Venv isolada `venv313` (`3.13.5`, `fastapi 0.167.0`, `pydantic 2.14.4`, `pydantic_core 2.50.5`, `psycopg 3.3.10`, `pytest 9.2.0`): `ArgsKwargs`, `#255` e `AUD-0017` funcionam integralmente (`75/75` unitários direcionados + `62/62` integração direcionados aprovados).

## 4. Commits na Branch `fase5/googleai-qa-automacao`

- `ac09910` — `QA-260(1): endurecer helpers/env.ts fail-closed e testar guardas de isolamento`
- `0404485` — `QA-260(2): corrigir AUD-0017 com proprietário autenticado, controle positivo, 422 estrito e prova de DB`
- `1cc7e04` — `QA-260(3): manter visual AUD-0003 e adicionar integração real em banco descartável`
- `4c6772c` — `QA-260(4): corrigir MEL-0012 com bloqueio efetivo de comandos, mídia, buffers e integração real`
- `098365b` — `QA-260(5): separar BUG-0056 (mídia/primeiro quadro/rede/agente) e vincular encerramento voluntário ao card 256`
- `20b36cf` — `QA-260(6): separar UI-Mock de integracao real e remover falsos positivos`
- `b3e5346` — `QA-260(7): revisar prontidao na home, testar /entrar React #418 e evidenciar GET /api/features duplicado`
- *(Commit 8 nesta entrega)* — `QA-260(8): configurar relatorios por execucao e atualizar docs/qa e matriz`

## 5. Bloqueios / Itens Dependentes de Terceiros ou Hardware

1. **PS5 físico (WebRTC/HDMI/áudio/DualSense Bluetooth-USB/Wi-Fi vs cabo real):** não exercitado por falta de console físico acoplado ao runner (**PS4 fora de escopo**).
2. **Correções de produto necessárias antes do fechamento dos cards afetados:** `AUD-0003` (estorno parcial em `owner_settlements`), `BUG-0093` (deduplicação de `GET /api/features` em `hooks.ts`/`features.ts` e `<h1>` bloqueado por `/catalog/home` na Home), `POST /admin/incidents` (`500` em `kind` inválido).
3. **Execução completa de `backend/unit_tests` em lote único no Windows:** travou em ~59% (`task-177`); contornado executando arquivos direcionados por módulo.

## 6. Comentários Prontos para Colar por Card

### Card #260
> Automação QA (Fase 2) atualizada na branch `fase5/googleai-qa-automacao` (worktree `AGY-QA-AUTOMACAO`):
> - Guardas fail-closed em `frontend/e2e/helpers/env.ts` validando frontend e `E2E_API_URL` independentemente, `/health` descartável, DB descartável, proxies/credenciais/redirects bloqueados (`env-guards.spec.ts`: **5/5**).
> - Separação explícita entre `[UI-MOCK]` e `[REAL]` (API real `8018` + DB `5438` + pagamento simulado + worker) em `AUD-0017` (`1/1`), `AUD-0003` (`4/5` — **1 bug real encontrado**), `MEL-0012` (`3/3`), `BUG-0056` (`5/5`), `CARD-256` (`3/3`) e suítes admin/perfil/auth/reservas/checkout/IA/segurança (`21/21` + re-run `2/2`).
> - Pendente: bancada física PS5 (**PS4 fora de escopo**) e correções de produto apontadas em `AUD-0003`, `BUG-0093` e `/admin/incidents`. CI E2E documentado em `docs/qa/PROPOSTA_CI_E2E.md` com cron `0 9 * * *` (06:00 BRT) e sem bloqueio de merge.

### Card #255 (`ArgsKwargs` Python)
> Investigação concluída sem alterar código ou dependências do repo: em `venv313` isolada (Python 3.13.5, `fastapi 0.167.0`, `pydantic 2.14.4`, `pydantic_core 2.50.5`, `psycopg 3.3.10`, `pytest 9.2.0`), `TypeAdapter(fn).validate_python(ArgsKwargs(...))` e os testes direcionados de `#255` e `AUD-0017` passaram sem erro de serialização (**75/75** unitários direcionados + **62/62** integração). No host global Windows, Python 3.14 (`3.14.2`) e 3.13 falham na coleta completa por ausência de `psycopg`/`argon2`/`pytest`, recomendando manter a execução em venv isolada compatível.

### Card AUD-0017
> E2E corrigido em `frontend/e2e/proprietario/aud0017-hours.spec.ts` (**1/1 aprovado** no stack isolado): autentica proprietário autorizado, valida controle positivo (`200`), exige `422` estrito para `10:00+03:00`, `10:00:30`, `25:00`, `10:75`, `abc`, `closes_at` inválido e inversão (`18:00-10:00`) — nunca aceitando `401/403/404` — e confirma ausência de persistência inválida no banco descartável.

### Card AUD-0003 / #257
> Mantido visual `[CT-01][UI-MOCK]` e adicionada integração real `[CT-02..05][REAL]` em banco descartável + pagamento simulado + `worker.tick()` (`frontend/e2e/proprietario/aud0003-payouts.spec.ts`):
> - Passaram (`4/5`): repasse válido R$20, concorrência `[200, 409]`, duplicidade `409`, incidente segurando e cancelando repasse, resolução parcial `owner_approved_cents=1000`, lock `409 settlement_changed`, idempotência `intent_id` e trilha de auditoria.
> - **FALHOU (`CT-05` — bug real no produto):** estorno parcial direto `POST /admin/payments/{pid}/refund` (`amount_cents=1000` sobre R$20) conclui o estorno (`completed`), mas `owner_settlements.owner_cents` permanece `2000` (esperado `1000`). Causa: `backend/app/services/payments.py:_finish_refund` (L252–270) não chama `owner_settlements.refresh` e `backend/app/services/owner_settlements.py:refresh` (L27–29) usa `reservation['total_cents']` sem deduzir `refunds` concluídos.

### Card MEL-0012
> E2E `frontend/e2e/ps5/mel0012-bug0056-session-media.spec.ts` corrigido e aprovado (**3/3**): `[UI-MOCK]` confirma `video.srcObject = null`, fechamento de `RTCPeerConnection`, zero comandos HTTP/DataChannel com `profile_state='interrompida'`, retomada automática, bloqueio por blur e backpressure (`bufferedAmount > 1024`); `[REAL]` valida heartbeat do agente revogando `session_input_tokens`, `403` em `input`/`webrtc-config`/`webrtc`, `401` em bearer inválido, rejeição de corrida `video_generation`, `propose_duplicate_name` limpando `profile_name_unique` e retomada. Captura HDMI/áudio real segue pendente de bancada física PS5.

### Card BUG-0056
> Teste desvinculado do encerramento voluntário e recriado em `frontend/e2e/ps5/bug0056-session-media.spec.ts` (`[BUG-0056][CT-01..05][REAL]`, **5/5 aprovados** em ambiente isolado): primeiro quadro (`video-ready` com crédito único + idempotência), ausência de mídia (`end_reason='failure'`, `seconds_used=0`, `recovery_minutes=30`), queda/reconexão/crédito proporcional, reinício/guarda do agente (`403`) e `connection-settings` LAN vs `internet_psn` (rejeição de IP inválido/`agent_id` extra). Permanece pendente validação de primeiro quadro, Wi-Fi/cabo, áudio e rede reais em **PS5 físico** (**PS4 fora de escopo**).

### Card #256
> Encerramento voluntário (`user_ended`) vinculado explicitamente ao Card #256 em `frontend/e2e/ps5/bug0056-session-media.spec.ts` (`[CARD-256][CT-01..03]`, **3/3 aprovados**): valida em UI e na API real com banco descartável que encerrar voluntariamente não gera crédito de recuperação nem abre remarcação (`recovery_available=false`, `409 not_recoverable`, e `recovery_minutes <= 1` sem estorno técnico indevido de 30 min).

### Card BUG-0093 (Desempenho + React #418)
> Revisados `helpers/perf.ts` e `desempenho/bug0093-perf.spec.ts` separando `shellVisibleMs` (SSR) de `mainVisibleMs` (`h1`). No stack isolado (`127.0.0.1:3018` + API `8018`, `n=5`):
> - **Bug real reproduzido (`CT-01` falhou 3/3):** `4x GET /api/features` em `/`, `3x GET /api/features` em `/jogos` e `2x GET /api/features` em `/como-funciona`. Causa: `useFeatures()` (`frontend/src/lib/features.ts:15-16`) dispara `useApi('/features', 60000)` sem cache/deduplicação compartilhada em `hooks.ts:11-78` entre `Sidebar`, `Footer`, `HomePage`, `GameCard` e `HeroCarousel`.
> - **Home `h1`:** `frontend/src/app/page.tsx:50-53` só monta `<h1>` dentro de `<HeroCarousel>` após `/api/catalog/home`, causando dependência direta da latência da API (`7909 ms` no achado anterior vs `411 ms` frio / `237 ms` warm na API isolada `8018`).
> - **`React #418` em `/entrar` (`CT-02`):** **0 ocorrências** no build `next start` isolado `3018` (`/entrar`, `/entrar?erro=google_cancelado`, `/entrar?proximo=%2Fjogos`). Achado anterior ocorreu no servidor `:3000`; produção não foi assumida.

### Card MEL-0125 / MEL-0045 / MEL-0123
> - `MEL-0125`: **11/11 aprovados** em Chromium no stack isolado `3018` (`mel0125-layout-matrix.spec.ts`); WebKit não re-executado nesta rodada e iPhone físico segue pendente.
> - `MEL-0045` (**2/2**) e `MEL-0123` (**3/3**): UI-Mock e integração real com banco descartável, `409 stale_profile`/`profile_reviewed`, RBAC admin vs superadmin + TOTP MFA e trilha de auditoria verificados e aprovados.
