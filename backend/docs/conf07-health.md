# CONF-07 — health público e diagnóstico

`GET /health` responde somente `status`, `database`, `payments_simulated`,
em qualquer `APP_ENV` (card 280: produção roda como `staging`).
Preserva HTTP 200, inclusive quando `status=degraded` e `database=false`,
o SELECT 1 e a isenção de manutenção. Mantém `Cache-Control: no-store`.
Exceções de conexão não são serializadas.

`HEALTH_PUBLIC_DETAILS=1` devolve as oito chaves no `/health`, somente com
`APP_ENV` em `development`, `dev`, `local`, `test` ou `qa`. Serve aos guardas de
E2E (`frontend/e2e/helpers/env.ts`) e de carga (`tests/performance/helpers/safety.py`),
que sem essa variável bloqueiam a execução. Não usar em produção.
Não há exceção para loopback: requisições via túnel chegam como `127.0.0.1`.

`GET /admin/health` oferece o diagnóstico anterior em todos os ambientes via
`require_role('admin')`, incluindo permissões administrativas e política MFA
existente. Visitante recebe 401; usuário/operador e MFA insuficiente recebem 403.
A rota obedece à manutenção existente; não introduz bypass administrativo.
Pelo rewrite do frontend, os caminhos públicos equivalentes usam `/api`.

## Consumidores

- `frontend/src/components/AppShell.tsx` (`Footer`): só `payments_simulated`.
- `agent/painel/services.py`, `instalacao.py`, `Controlar-Servico.ps1`,
  `installer/engine.py`: só o status HTTP.
- `_orchestrator/telemetry.py` (fora do repo): latência/status; `env` é apenas
  registrado e passa a `null`.
- Guardas de E2E e carga: ver `HEALTH_PUBLIC_DETAILS` acima.
