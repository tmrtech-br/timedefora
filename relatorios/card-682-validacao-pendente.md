# Card 682 — validação pendente

- Testes unitários locais: `PYTHONPATH=backend python -m pytest -q backend/unit_tests/test_card682_capacity.py` (6 aprovados).
- Selos: `node --test frontend/tests/card682-agent-capacity.test.cjs` (1 aprovado); cobre vencedores diferentes, iguais, empates e ausência de vagas.
- TypeScript: `tsc --noEmit --incremental false -p frontend/tsconfig.json` aprovado usando dependências montadas temporariamente em `frontend/node_modules`; montagem removida ao final.
- PostgreSQL descartável: executar `pytest -q backend/tests/test_agent_capacity.py backend/tests/test_agents_fleet.py` no CI. Inclui disputa de reserva, redução concorrente, redução com reservas, diagnóstico, mensagem e faixas; não executado localmente.
- Dependência: na rodada anterior, 6 testes de `agent/tests/test_n12_policy.py` falharam por ausência de `Cryptodome` no Python 3.14 local; 108 passaram. Confirmar no CI com as dependências declaradas.
- Playwright e comparação visual: não executados. A última telemetria do controlador disponível era antiga e não comprova as condições de proteção; executar somente após nova telemetria válida e sob `Global\tdf-teste-pesado`.
- Fidelidade: a seleção mostra cartões, estados, barras e os dois selos; a página de agentes ainda usa a lista semanal existente em lugar da linha do tempo completa do protótipo, e a fidelidade visual não foi comprovada.
