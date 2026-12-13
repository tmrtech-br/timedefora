# CONF-03 — documentação pública

`/docs`, `/docs/oauth2-redirect` e `/openapi.json` ficam desligados (404) por
padrão, inclusive em `staging` e para admin. Só abrem com `APP_ENV` (ignorando
caixa e espaços) em `development`, `dev`, `local` ou `test`. Qualquer outro
valor, vazio ou desconhecido, fecha (falha segura). ReDoc segue desligado.
A política é lida ao iniciar o processo; não há flag para reabrir as docs.

Atenção: se `APP_ENV` não estiver definido, o default de `backend/app/config.py:45`
é `development` (docs abertos). Isso difere de `APP_ENV=""`, que fecha as docs.
Sempre definir `APP_ENV` no deploy. `scripts/ops/Iniciar-Api.ps1:28` define
`APP_ENV=staging`, que mantém as docs fechadas com esta regra. O default de
configuração não foi alterado pelo CONF-03.

Não existem aliases `/api/*` no backend: `frontend/next.config.ts:39` remove
o prefixo `/api` pelo rewrite. O bloqueio na rota real cobre esse caminho.
Os testes também verificam ausência de aliases diretos. A busca no frontend e
CI não encontrou dependência do schema OpenAPI servido pela API.

`/health` tem política própria (CONF-07): `production`, `commercial` e
`comercial` reduzem os diagnósticos públicos. Essa política não é afetada pelo
CONF-03; em `staging`, os diagnósticos continuam expostos.

Validação offline, a partir da raiz do worktree, em PowerShell:

```powershell
$env:PYTHONPATH = 'backend'
$env:APP_ENV = 'test'
E:/LocadoraOnline/_envs/agent-win313/Scripts/python.exe -m pytest backend/unit_tests/test_public_docs.py backend/unit_tests/test_public_health.py -q --tb=short
```

Antes da correção: 12 falhas e 36 aprovações, confirmando a exposição em
`staging`, vazio e desconhecido. Depois: 71 aprovações nas suítes de docs e
health, incluindo os papéis visitante/customer/admin, ambientes locais abertos
e disponibilidade de health, login (validação de entrada), sessão e ping.
Os testes não iniciam servidor nem acessam banco.

Isso não implementa CONF-01 nem muda providers ou validação de configuração.
Publicação depende do coordenador/owner,
revisão independente e aprovação humana `thiago-aprovado` no PR sensível.
