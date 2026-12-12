# CONF-03 — documentação pública

`APP_ENV=production`, `commercial` ou `comercial` (ignorando caixa e espaços)
desliga Swagger, seu callback OAuth e OpenAPI HTTP, inclusive para admin.
Desenvolvimento e staging mantêm o comportamento anterior; ReDoc continua desligado.
A política é lida ao iniciar o processo. Não há flag para reabrir docs comerciais.

Fatos: `app/main.py` definia `/docs` condicionado a `settings.is_production`,
mas omitia `openapi_url` e portanto mantinha `/openapi.json` público.
Não existem aliases `/api/*` no backend: `frontend/next.config.ts:38` remove
o prefixo `/api` pelo rewrite. O bloqueio na rota real cobre esse caminho.
Os testes também verificam ausência de aliases diretos.

Validação offline: `cd backend` e
`../.venv/Scripts/python.exe -m pytest unit_tests/test_public_docs.py -q`.
Antes da correção: 12 falhas e 6 aprovações; falha confirmada no OpenAPI de produção
e Swagger nos aliases comerciais. Depois: 18 aprovações.

Risco de rollout: o domínio atual continua staging e, intencionalmente, continua
expondo documentação. Isso não implementa CONF-01 nem muda providers ou validação
de configuração. Mudança de ambiente/publicação depende do coordenador/owner,
revisão independente e aprovação humana `thiago-aprovado` no PR sensível.
