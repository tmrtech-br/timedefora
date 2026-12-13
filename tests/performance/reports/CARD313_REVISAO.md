# Card #313 — correções da revisão independente

Data: 13/12/2026. Sessão Orca: `89419c0a-0867-4cce-96bd-701c31eedf10`.
Base conferida com fetch: `eabf8e97100d967991c80ceb23b6fcd78b617ae0`, igual a
`origin/main` no início da implementação. Branch: `orca/fix-qatools313`.
O commit de entrega é o commit que introduz este relatório (`git log -1 --format=%H -- tests/performance/reports/CARD313_REVISAO.md`).

## Correções e limites

- F1: `load/k6_load.js` bloqueia incondicionalmente na inicialização, antes de
  qualquer transporte. **O k6 legado fica indisponível**, inclusive com flags
  aparentemente seguras. Não há formato de atestado aceito, override ou launcher
  implementado. Seu orçamento efetivo é zero requisições; não existe caminho
  alternativo sem preflight/tetos. Para executar carga, usar `load/run_load.py`,
  que mantém o preflight efetivo e os limites independentes existentes. Uma futura
  reativação do k6 exige launcher com atestado verificável da instância e orçamento
  global, incluindo múltiplos VUs; não basta uma variável booleana.
- F2: `helpers/safety.py`, `verify_qa_process_identity`, enumera listeners mesmo
  com PID explícito, filtra endereço/porta do destino e inspeciona o listener.
  Aceita mesmo PID ou ancestralidade verificável entre alvo e listener; irmãos
  com supervisor comum não bastam. Falta de listener/PID, acesso negado e processo
  encerrado bloqueiam. `require_listener=False` permanece apenas para transporte
  sintético sem PID; fornecer PID nunca desliga a verificação.
- F3: `assert_safe_target_url` e `assertSafeTargetUrlSync` rejeitam explicitamente
  porta 8000, inclusive nos hosts IPv4, localhost e IPv6. Negativos são validação
  pura de strings, sem abrir conexão.
- F4: `_stage_role` deriva o papel da suíte e do estágio; `_evaluate_stage`
  rejeita papel explícito divergente como `invalid_metrics`. Load com 700/1400ms
  e `intentional_stress` não retorna sucesso, inclusive pelo `main()` do runner.
- F5: CT-06 exercita cada PGHOST/PGHOSTADDR/PGSERVICE/PGSERVICEFILE separadamente,
  limpando a variável antes do próximo caso, confere a variável citada no bloqueio
  e mantém controle positivo com ambiente limpo. Não conecta ao PostgreSQL.
- F6: CT-01 cria áudio com OscillatorNode/MediaStreamDestination, confirma
  AudioContext ativo após gesto real e áudio/vídeo vivos no consumidor antes da
  interrupção; depois exige áudio encerrado, srcObject ausente e peers fechados.
  **Isso não aprova privacidade física, silêncio no console/agente nem drenagem de
  buffers de áudio reais: continuam pendentes de bancada.**

## F7 — referência correta e itens a descartar futuramente

Entrega #264 vigente: revisão `7cbcb807f82ed10ea792ba4ed60bbe20d25ab36b`,
merge `b4818c4d146da91d16f6abf4dfb8c17f9560c34e` (#366).
A revisão é ancestral da base `eabf8e97100d967991c80ceb23b6fcd78b617ae0` usada
nesta reprodução. Não executar o benchmark do HEAD legado `c5889a15c14c5f9e70390245ab6a4b3d5ce83f93`.

Lista para avaliação do coordenador, **sem apagar ou alterar estes itens**:

1. Checkout legado `E:\LocadoraOnline\_worktrees\AGY-QA-PERFORMANCE` em
   `fase5/googleai-qa-performance`, se ainda estiver no HEAD `c5889a1` descrito
   no relatório independente: atualizar ou descartar somente pelo fluxo autorizado.
2. `agent_capacity_report.json` histórico de `0eb32f3` e evidência 10/11 de
   `RELATORIO_CONCORRENCIA.md`: não reutilizar como resultado da entrega vigente;
   preservar como histórico identificado, sem apagamento nesta tarefa.
3. Cópias extraídas em `_orchestrator/reports/scratch_qareview/main` e sondas
   daquele scratch: descartar como fontes de implementação/reprodução corrente;
   conservar o relatório da revisão e fixar hashes ao reproduzir.

## Verificação offline

Sem dependências instaladas. Python existente:
`%LOCALAPPDATA%/LocadoraOnline-qa/venv313/Scripts/python.exe`.
Playwright/Next reutilizados do node_modules existente do worktree de automação,
por junction local. Frontend desta branch iniciado apenas em `127.0.0.1:55494`,
com `NEXT_TELEMETRY_DISABLED=1`; API do CT-01 inteiramente mockada. Não iniciados
backend, PostgreSQL, ConsoleAgent, encoder real ou hardware. Nenhum teste real
contra produção, Supabase ou porta 8000. Nenhum regressivo completo ou CI.

Comandos (a partir da raiz, `python` representa o Python acima):

```text
python -B -m pytest tests/performance/test_review_313.py tests/performance/test_safety_guards.py tests/performance/test_runner_thresholds.py tests/performance/test_agent_capacity_benchmark.py -q -p no:cacheprovider -m "not perf_real"
node frontend/node_modules/@playwright/test/cli.js test --config tests/performance/.scratch313/playwright.config.cjs mel0012-bug0056-session-media.spec.ts env-guards.spec.ts --grep "CT-01|GUARDAS"
python -B tests/performance/check_review313_mutations.py --playwright
```

Config Playwright usada: testDir absoluto `frontend/e2e` desta branch, workers=1,
timeout=60000 (igual ao config versionado), reporter=list, baseURL
`http://127.0.0.1:55494`, sem flag de autoplay. E2E_QA_OPT_IN=1 e E2E_BASE_URL
nessa mesma URL. Resultados e logs locais em `.scratch313/` (ignorado pelo Git).

Resultado: 8 testes Playwright aprovados (7 guards e CT-01 de mídia).
Suíte Python final: **234 aprovados, 2 reais deselecionados**, em 12,89s;
inclui os 26 testes novos. Os 8 testes Playwright passaram em 14,7s.

Mutações em cópias, nunca por reversão na árvore de implementação:

| Mutação | Falhas esperadas detectadas |
|---|---:|
| F1: k6 original da base | 3 |
| F2: safety original, PID sem listener | 9 |
| F3 Python: safety original, porta reservada | 3 |
| F3 TS: env.ts original, porta reservada | 1 |
| F4: metrics original, papel declarado | 7 |
| F5: remoção dos dois loops PG* na cópia | 1 |
| F6: fake deixa de entregar trilha de áudio | 1 |
| F7: denominador efetivo trocado por duração configurada | 1 |

O executor de mutação exige exit 1 e evidência de assertion/expect/DID NOT RAISE;
erro de coleta não conta como mutante detectado. Para F7 é usado o teste existente
`test_fps_denominator_uses_effective_duration_not_configured`.

Primeiras tentativas locais: chamada incorreta da assinatura do avaliador em um
teste novo (corrigida); CT-01 sem opt-in (guard bloqueou corretamente); timeout
de scratch de 30s insuficiente durante compilação fria (usado 60s, como no config
versionado). Nenhuma assertion existente foi removida ou afrouxada. Next gerou
`next-env.d.ts` e `tsconfig.json`; ambos restaurados antes da entrega.

Fora do escopo: código de produto, integrações reais financeiras/API/DB,
benchmark real/NVENC, bancada PS5, deploy, PR, etiquetas e aprovação independente.
Revisão por Claude permanece pendente.
