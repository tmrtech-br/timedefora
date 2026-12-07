# Plano de Testes de Segurança, Carga, Stress e Desempenho

> **Escopo:** ambiente **LOCAL isolado** (`127.0.0.1` / `localhost`). Nunca executar contra `timedefora.com.br` ou `api.timedefora.com.br`.  
> **Restrição:** nenhum código de produção foi alterado; vulnerabilidades ou pontos de atenção identificados estão documentados abaixo com `arquivo:linha`.

---

## 1. Matriz de Segurança (Auditoria Estática + Testes Negativos)

Cobertura automatizada adicionada em [`backend/tests/test_security_negative.py`](../backend/tests/test_security_negative.py).

| # | Item | Status | Evidência (`arquivo:linha`) | Observações / Riscos |
|---|---|---|---|---|
| 1 | Autorização entre usuários (IDOR: reservas, sessões, perfil, suporte) | **CONFIRMADO** | `backend/app/routers/play.py:184-191,214-219,370-372,377-382,432-436,666-673,731-746`; `backend/app/services/sessions.py:480-492,505-514`; `backend/app/routers/me.py:164-170,244-249,427-432` | Verifica `user_id` do `Principal` (ou `authorize_staff(..., require_mfa=True)` quando staff) e retorna `404` para evitar enumeração de UUIDs. |
| 2 | Rotas admin e proprietário sem permissão / sem MFA | **CONFIRMADO** | `backend/app/routers/admin.py:35-37`; `backend/app/core/deps.py:95-113`; `backend/app/routers/owner.py:32-50`; `backend/app/routers/play.py:27-30` | `require_role` exige papel mínimo, `is_allowed` e MFA ativo/verificado para staff. Proprietário puro (`owner` sem `client`) é bloqueado em rotas de jogador. |
| 3 | Rate limit / brute force no login e MFA | **CONFIRMADO** (código) / **NAO VALIDADO** (concorrência real) | `backend/app/services/auth.py:152-170,275-307`; `backend/app/core/security.py:80-95`; `backend/app/core/deps.py:171-200` | Login limita por IP (30/15min), e-mail (10/15min) e trava conta após 8 falhas (15min). MFA serializa por usuário (`for update`) e bloqueia por 15min após 5 erros. Depende de `TRUSTED_PROXY_IPS` ou `TDF_CLIENT_IP_SECRET` corretos atrás de proxy. |
| 4 | Enumeração de usuários (cadastro, login, recuperação) | **CONFIRMADO** | `backend/app/services/auth.py:89-91,157-162,208-212`; `backend/app/routers/auth.py:88-91` | Login executa `verify_password(None, password)` (custo Argon2id constante) e retorna `401 invalid_credentials`; `forgot_password` retorna sempre `200` genérico; cadastro retorna `email_unavailable` genérico (apenas `username` público retorna `username_taken` em `auth.py:87-88`). |
| 5 | CORS e CSRF | **CONFIRMADO** | `backend/app/main.py:61-63,76-83,107-111` | `CORSMiddleware` sem `*`, com `settings.cors_origins`; `security_middleware` bloqueia `Origin` fora da allowlist (`403 bad_origin`) e exige double-submit `X-CSRF-Token` == `lp_csrf` (`403 csrf`). |
| 6 | Cabeçalhos de segurança (API + Next.js) | **CONFIRMADO** (API) / **NAO VALIDADO** (runtime Next.js) | `backend/app/main.py:114-120`; `frontend/next.config.ts:7-28,41-43` | API envia `nosniff`, `DENY`, `Referrer-Policy`, `Cache-Control: no-store` e HSTS quando `COOKIE_SECURE=true`. Next.js define CSP, `Permissions-Policy`, `X-Frame-Options: DENY` e `poweredByHeader: false` (CSP usa `'unsafe-inline'` em `script-src` por compatibilidade Next.js). |
| 7 | Validação de entrada (SQLi, XSS armazenado, tamanhos) | **CONFIRMADO** (SQLi/tamanhos) / **PROVAVEL** (XSS) | `backend/app/core/db.py:116-130`; `backend/app/routers/auth.py:18-46`; `backend/app/routers/common.py:16-21`; `backend/app/routers/play.py:313,875-876` | Consultas usam parâmetros `%s` e `psycopg.sql.Identifier`; `heartbeat` usa tupla fixa `fields`. Tamanhos limitados por Pydantic (`max_length`) e stream de webhook limitado a 64 KiB. XSS depende de escape padrão do React (não executado em browser). |
| 8 | Upload de arquivos e validação de URL | **CONFIRMADO** | `backend/app/routers/me.py:99-136,212-234`; `backend/app/routers/play.py:695-757`; `backend/app/services/support_attachments.py:22-32` | Avatar (2 MB) e anexos (1 MB) validam magic bytes, re-encodam via Pillow removendo EXIF e usam UUID no nome; download envia `X-Content-Type-Options: nosniff`. Contas vinculadas validam regex `https://` estrita (sem `javascript:` ou IP local). |
| 9 | Token de entrada de sessão (`X-Input-Token`) | **CONFIRMADO** | `backend/app/routers/play.py:476-546`; `backend/app/services/sessions.py:212-230` | Token opaco armazenado como SHA-256 em `session_input_tokens`, vinculado a `session_id`, checando revogação, expiração contratual e `profile_guard`. |
| 10 | Webhooks / pagamento sem assinatura | **CONFIRMADO** | `backend/app/routers/play.py:302-331`; `backend/app/services/payment_providers.py:34-36,116-131` | `verify_mp_signature` valida `ts` + `v1` (HMAC-SHA256 com `hmac.compare_digest` e janela antirreplay de 600s). Falhas retornam `401` com rate limit por IP. Provedor `simulated` é recusado em produção (`config.py:110-111`). |
| 11 | Cookies (`Secure`, `HttpOnly`, `SameSite`) | **CONFIRMADO** (código) / **NAO VALIDADO** (TLS prod) | `backend/app/routers/common.py:24-30`; `backend/app/config.py:116-117` | `lp_session` usa `HttpOnly=True`, `SameSite=lax`, `Secure=settings.cookie_secure`; `lp_csrf` usa `HttpOnly=False` (double-submit), `SameSite=lax`. Startup aborta em produção se `COOKIE_SECURE=false`. |

---

## 2. Como Subir o Ambiente Local Isolado (Sem `dev.py` e Sem Produção)

O repositório documenta a subida manual isolada em [`README.md`](../README.md#L59-L80) e a configuração em [`backend/app/config.py`](../backend/app/config.py#L44-L118).

### 2.1 Banco de dados PostgreSQL isolado
Suba apenas o container local de banco (ou use instância local dedicada, nunca a de produção):
```powershell
docker compose up -d db
```
Ou crie um banco descartável `locaplay_perf` / `locaplay_test` no PostgreSQL local (ex.: porta `5432`).

### 2.2 Variáveis de ambiente da API (sessão de teste local)
```powershell
cd backend
$env:APP_ENV = "development"
$env:DATABASE_URL = "postgresql://postgres:postgres@127.0.0.1:5432/locaplay_perf"
$env:APP_SECRET_KEY = "chave-local-apenas-para-testes-automatizados-000000"
$env:PAYMENT_PROVIDER = "simulated"
$env:EMAIL_PROVIDER = "dev"
$env:MP_WEBHOOK_SECRET = "whsec-local-test"
$env:FRONTEND_URL = "http://localhost:3000"
$env:CORS_ORIGINS = "http://localhost:3000"
$env:COOKIE_SECURE = "false"
$env:DB_POOL_MAX_SIZE = "10"
$env:DB_HEARTBEAT_POOL_MAX_SIZE = "2"
```

### 2.3 Migrations, Seed e API na porta `8010`
```powershell
python -m app.migrate
python -m app.seed --admin
python -m app.seed --demo --demo-queue
uvicorn app.main:app --host 127.0.0.1 --port 8010
```

### 2.4 Frontend local (para testes Playwright)
Em outro terminal:
```powershell
cd frontend
$env:API_URL = "http://127.0.0.1:8010"
npm run build
npm run start -- -p 3000
```
*(Ou `npm run dev` se quiser medir em modo dev, sabendo que `next start` reflete melhor a latência real de produção.)*

---

## 3. Comandos Exatos de Execução

### A) Bateria de Segurança (Pytest — banco `locaplay_test` descartável)
```powershell
cd backend
$env:TEST_DATABASE_URL = "postgresql://postgres:postgres@127.0.0.1:5432/locaplay_test"
pytest tests/test_security_negative.py -v
```

### B) Carga e Stress da API (`asyncio` + `httpx`, trava estrita para `127.0.0.1`/`localhost`)
Arquivo: [`backend/perf_tests/load_test.py`](../backend/perf_tests/load_test.py)

Execução padrão (rampa `5 -> 50 -> 200` VUs, 15s por estágio, contra `http://127.0.0.1:8010`):
```powershell
cd backend
$env:PERF_EMAIL = "<email_jogador_demo>"
$env:PERF_PASSWORD = "<senha_jogador_demo>"
$env:PERF_AGENT_TOKEN = "<token_agente_simulado_local>"   # opcional: ativa concorrência POST /agents/heartbeat
python perf_tests/load_test.py --url http://127.0.0.1:8010 --stages 5,50,200 --stage-seconds 15
```
*Nota:* para reproduzir especificamente o cenário do **BUG-0093** (esgotamento do pool de 10 conexões gerais + 2 reservadas de heartbeat, ver [`backend/app/config.py:49-52`](../backend/app/config.py#L49-L52) e [`backend/app/core/db.py:34-57`](../backend/app/core/db.py#L34-L57)), mantenha `DB_POOL_MAX_SIZE=10`, `DB_HEARTBEAT_POOL_MAX_SIZE=2` e passe `PERF_AGENT_TOKEN` com `--heartbeat-workers 4 --heartbeat-interval 0.2`.

### C) Desempenho de Tela (Playwright — trava estrita para `localhost`/`127.0.0.1`)
Arquivo: [`frontend/e2e/performance.spec.ts`](../frontend/e2e/performance.spec.ts)
```powershell
cd frontend
$env:E2E_BASE_URL = "http://localhost:3000"
$env:PERF_EMAIL = "<email_jogador_demo>"
$env:PERF_PASSWORD = "<senha_jogador_demo>"
npx playwright test e2e/performance.spec.ts
```

---

## 4. Critérios de Aceite

| Bateria | Métrica | Alvo |
|---|---|---|
| Segurança (`pytest`) | Testes negativos | **100% passando**, `0` respostas `5xx` |
| Carga/Stress (`5 -> 50 VUs`) | Latência `p95` catálogo (`/catalog/*`) | `<= 300 ms` |
| Carga/Stress (`5 -> 50 VUs`) | Latência `p95` autenticado (`/me/reservations`, `/sessions/{sid}`) | `<= 500 ms` |
| Carga/Stress (`200 VUs` pico) | Erros `5xx` e `PoolTimeout` | **0%** (`0` erros `5xx`, `0` `PoolTimeout`) |
| Carga/Stress (`200 VUs` pico) | Latência `p95` global / `POST /agents/heartbeat` | `<= 800 ms` / `<= 200 ms` |
| Frontend (Playwright) | Tempo até conteúdo útil (`desktop` 1280x800) | `<= 3000 ms`, `0` erros `5xx` |
| Frontend (Playwright) | Tempo até conteúdo útil (`mobile` 390x844) | `<= 5000 ms`, `0` erros `5xx` |

---

## 5. Riscos e Limitações

- **Execução pendente:** os scripts e testes foram elaborados por análise estática (sem shell nesta etapa); a validação em runtime depende da execução pelo orquestrador/Claude no ambiente local.
- **Pool de banco e Uvicorn workers:** com `DB_POOL_MAX_SIZE=10` e `DB_HEARTBEAT_POOL_MAX_SIZE=2` por processo (`backend/app/config.py:49-52`), múltiplos workers `--workers N` multiplicam conexões por `N` e podem saturar o `max_connections` do PostgreSQL/Supabase se não dimensionados juntos.
- **XSS e CSP no navegador:** a proteção contra XSS armazenado foi inferida pelo uso de JSON na API e escape padrão do React, mas a renderização efetiva e eventuais violações de CSP dependem de execução E2E no browser.
- **Playwright com dados autenticados:** sem `PERF_EMAIL`/`PERF_PASSWORD`, o spec mede `/jogos` e `/jogos/{slug}`; `/perfil` e `/sessoes/{id}` exigem usuário autenticado e reserva ativa/confirmada do seed demo.
