# CONF-07 — health público e diagnóstico

Com `APP_ENV=production`, `commercial` ou `comercial` (caixa/espaços ignorados),
`GET /health` responde somente `status`, `database`, `payments_simulated`.
Preserva HTTP 200, inclusive quando `status=degraded` e `database=false`,
o SELECT 1 e a isenção de manutenção que os consumidores já recebiam.
Mantém `Cache-Control: no-store`. Exceções de conexão não são serializadas.
Desenvolvimento/staging mantêm exatamente as oito chaves anteriores.
Não há flag adicional: a seleção é exclusivamente por ambiente.

`GET /admin/health` oferece o diagnóstico anterior em todos os ambientes via
`require_role('admin')`, incluindo permissões administrativas e política MFA
existente. Visitante recebe 401; usuário/operador e MFA insuficiente recebem 403.
A rota obedece à manutenção existente; não introduz bypass administrativo.
Pelo rewrite do frontend, os caminhos públicos equivalentes usam `/api`.

## Fatos encontrados no repositório

- `frontend/src/components/AppShell.tsx:122` declara provider e simulação;
  `Footer` consulta `/health` e usa `payments_simulated` para o aviso de teste.
  O nome do provider não é usado nessa decisão. Ausência do booleano seria
  interpretada como pagamento real: por isso o mínimo público o conserva.
- `frontend/e2e/helpers/env.ts:470` e `tests/performance/helpers/safety.py:704`
  validam status/database, ambiente, providers, simulação e consoles. Continuam
  recebendo o contrato antigo nos ambientes de teste; em produção, a falta de
  metadados bloqueia esses guardas de forma segura, como esperado.
- `agent/painel/services.py:97` usa HTTP 2xx; `agent/painel/instalacao.py:389`
  e `agent/painel/Controlar-Servico.ps1:81` usam HTTP 200.
- `frontend/e2e/smoke/public-smoke.spec.ts:47` verifica saúde pública.
  `backend/tests/test_security_negative.py:165` consulta health em teste integrado.
- `/api/*` é rewrite em `frontend/next.config.ts:38`, não alias do backend.

Hipótese não validada: configuração real de Cloudflare e scripts Iniciar-Tudo
instalados fora do repo podem ter outros consumidores. Não foram acessados,
nem foi feito teste em produção/hardware. A resposta de staging foi preservada
para reduzir esse risco; o owner deve validar probes antes de mudar o ambiente.

## Evidência e limites

Testes offline via TestClient sem lifespan, com pool, manutenção e sessão
substituídos por fixtures sintéticas; nenhum banco ou servidor real utilizado.
Antes da correção, os 21 casos iniciais tiveram 19 falhas e 2 aprovações.
Depois, 23 casos aprovados, incluindo permissão negada e booleano de provider real.
Comando: `cd backend` e
`../.venv/Scripts/python.exe -m pytest unit_tests/test_public_health.py -q`.

CONF-01 permanece pendente: não se alterou provider nem a validação de pagamentos.
Fato adicional: `Settings.validate` já rejeita simulated quando o ambiente é
exatamente `production`; isso não demonstra conclusão do CONF-01 nem protege o
domínio comercial que atualmente informa staging. Os aliases comerciais desta
política local não mudam `Settings.is_production` ou a validação de pagamentos.
O endurecimento não se ativa no domínio atual até uma decisão de rollout.
Revisão independente, etiqueta `sensivel`, aprovação `thiago-aprovado` com link
do futuro PR e publicação pertencem ao coordenador/owner. Sem push/PR/deploy,
reinício, migração, teste de carga ou regressivo centralizado nesta execução.
