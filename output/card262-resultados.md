# Card #262 — BUG-0093: pool e middleware de manutenção

## Entrega

`backend/app/main.py::_maintenance_status` passa a usar a conexão autocommit do pool para sua única leitura, sem abrir `tx()` de auditoria/contexto/barreira de exclusão de usuário. A consulta lê somente `global_settings`, não referencia usuário e não grava dados. `maintenance.status`, locks de gravação/agendamento, rotas administrativas, relógio e payloads permanecem iguais. Não há cache nem aumento do pool. O middleware continua consultando o banco em cada requisição protegida: commits de outros processos ficam visíveis sem invalidação distribuída, e rollback não altera o estado publicado.

Instrumentação DEBUG, sem identificadores/payloads, separa fila do AnyIO, serviço, entrada na conexão e consulta. No benchmark, um wrapper mede individualmente aquisição do pool e amostra estatísticas do pool/threads a cada 250 ms. PostgreSQL monitora consultas >=100 ms, espera por lock e deadlocks. Instrumentação de entrada na transação do baseline inclui aquisição + BEGIN + contexto/barreira, e não é chamada de espera pura. `monotonic()` no Python/Windows utilizado tem quantização próxima de 16 ms; valores zero de fase não significam custo zero. Aquisição usa `perf_counter()` de maior resolução.

## Método e resultados A/B

12/12/2026, worktree exclusiva `orca/bug262-pool-manutencao`, base de código `a0fb7a9` acrescida de instrumentação. O harness contém o caminho exato da função baseline instrumentada para repetição sem trocar arquivos/branch. Candidato identificado pelo SHA-256 de `main.py` em `card262-evidencias.json`.

PostgreSQL 18.4 próprio em 127.0.0.1:5449, API própria em 127.0.0.1:8029, um processo Uvicorn, pool geral máximo 10, pool heartbeat configurado 2 (não exercitado por carga). APP_ENV=test, PAYMENT_PROVIDER=simulated, EMAIL_PROVIDER=dev, worker desligado. Seed de 50 usuários/12 jogos/6 consoles simulados, snapshot restaurado antes de cada variante. 25 sessões pré-autenticadas; 5 VUs/10 s de aquecimento separados de 100 VUs/40 s, think time aleatório 150–450 ms (nominal 300), limite 200 RPS, seed aleatória 262. Mistura de endpoints e limites do motor existente preservados. Concorrência e duração iguais; o agendamento concorrente e o número concluído variam. Nenhum ConsoleAgent/processo de produção foi operado; heartbeat sintético desabilitado no manifest desta carga.

| Rodada | Variante | Requisições em 100 VUs | p95 ms | p99 ms | RPS | Erros inesperados |
|---|---|---:|---:|---:|---:|---:|
| A1 (`base3`) | transação original | 6374 | 416,20 | 602,23 | 153,63 | 0 |
| B1 (`candidate1`) | leitura autocommit | 6542 | 294,18 | 408,82 | 156,37 | 0 |
| A2 (`base4`) | transação original | 6213 | 430,15 | 551,07 | 153,20 | 0 |
| B2 (`candidate2`) | leitura autocommit | 6304 | 365,70 | 502,37 | 151,18 | 0 |

Todas as respostas medidas foram 200/204, sem 429, 5xx ou timeouts. As quatro rodadas válidas atenderam às metas iniciais globais p95<=500/p99<=1000 ms. Candidato melhora p95/p99 nos dois pares; não há ganho consistente de RPS. Resultados por endpoint, distribuições e estatísticas brutas dos estágios estão no JSON de evidências.

Perfil abaixo inclui pré-login/aquecimento, portanto não deve ser confundido com o percentil HTTP do estágio de 100 VUs:

| Rodada | Espera pool p99 ms | Máxima ms | Espera acumulada ms | Aquisições | Fila AnyIO p99 ms | Pico threads / esperando |
|---|---:|---:|---:|---:|---:|---:|
| A1 | 16,600 | 162,438 | 8945 | 18861 | 62 | 40 / 1 |
| B1 | 8,270 | 72,453 | 4948 | 19406 | 32 | 37 / 0 |
| A2 | 18,625 | 173,803 | 12788 | 18282 | 62 | 40 / 19 |
| B2 | 10,790 | 89,883 | 7593 | 18752 | 46 | 31 / 0 |

Sem erros de aquisição. Serviço da manutenção p99: 31 ms nos dois baselines, 16 ms nos candidatos. Nas amostras de banco dos quatro estágios: zero locks pendentes, zero deadlocks. No recorte de logs SQL do segundo par (incluindo login/aquecimento): zero consultas >=100 ms e zero mensagens de espera por lock/deadlock. Esse recorte não foi gravado separadamente no primeiro par; não se inventou resultado. Amostragem não exclui eventos curtos entre coletas. Pico de RAM dos estágios 64,30–64,70% (média/pico detalhados no JSON); guardas de RAM<=75%, pressão normal, zero jogos e telemetria <=180 s permaneceram ativos. Uma tentativa anterior abortou por telemetria velha e foi descartada, até o coordenador ativar coleta a cada 60 s.

## Fato x hipótese

- **Fato:** houve contenção transitória do pool e do AnyIO. Pico de 10 conexões não prova saturação sustentada; aquisições sequenciais não são duas conexões simultâneas. Não houve timeout de aquisição nas rodadas válidas.
- **Fato:** a transação de auditoria da manutenção acrescentava BEGIN/contexto/barreira/commit para uma leitura simples. Retirá-la reduziu espera e latência nos dois pares.
- **Fato:** o gerador existente carrega um contexto SSL por cliente, mesmo para HTTP. Experimento isolado: criar 100 clientes levou 19,700 s; compartilhar um contexto SSL padrão levou 0,059 s. Baselines exploratórios sem esse ajuste tinham p99 ~14,1 s (preliminar p95 441,79/p99 14118,24/RPS78,85; repetição p95 470,72/p99 14154,55/RPS78,53). Esses dados não foram usados para atribuir ganho ao backend. A/B válidos compartilham o mesmo contexto SSL e os mesmos guardas HTTP do motor; não alteramos a suíte geral de performance do AGY.
- **Hipótese:** esse custo do gerador pode explicar parte da cauda dos relatórios históricos. Não foi reexecutado o commit histórico `0eb32f3`; portanto não atribuímos todo BUG-0093 histórico ao cliente nem ao middleware.
- **Decisão:** cache curto não é necessário para este ganho e introduziria atraso de consistência entre processos. Aumento de pool/workers não é sustentado pelos resultados atuais; manter 10 + reserva de heartbeat e dimensionar futuramente pelo orçamento total do banco, número de processos e carga representativa.

## Testes e evidências

Interpretador existente `E:/LocadoraOnline/_worktrees/bug283-psn-link-502/.venv/Scripts/python.exe`, sem instalar ou alterar dependências nessa worktree; bytecode e cache pytest desativados. Python 3.11.9; FastAPI 0.167.0, Starlette 1.10.0, psycopg 3.3.10, psycopg-pool 3.3.4, httpx 0.29.0, AnyIO 4.16.0, psutil 7.2.2, Uvicorn 0.56.0. Um aviso de depreciação Starlette/TestClient, sem falha.

No diretório `backend`, `PYTHONDONTWRITEBYTECODE=1`:

```text
python -m pytest -q unit_tests/test_maintenance_probe.py::test_read_only_probe_uses_single_autocommit_read_without_audit_transaction -p no:cacheprovider
ANTES: 1 falhou (a leitura abriu tx de auditoria).

python -m pytest -q unit_tests/test_maintenance_probe.py unit_tests/test_slow_request_logging.py unit_tests/test_network_routes.py unit_tests/test_bug_0093_pool_and_cache.py -p no:cacheprovider
DEPOIS: 35 passaram.

TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5449/locaplay262_test
APP_ENV=test
python -m pytest -q tests/test_maintenance.py -p no:cacheprovider
DEPOIS: 6 passaram (banco descartável exclusivo).
```

Testes cobrem leitura única sem transação, instrumentação e propagação de falhas, 503/CORS permitido e negado, `/me/session`, rotas abertas/OPTIONS/heartbeat/lease, exceções superadmin/MFA e pool reservado do heartbeat. Integração cobre commit externo, rollback, exclusão confirmada, horários exatos de início/fim, manutenção imediata vencida e as validações administrativas existentes.

Reprodução local: inicializar cluster próprio, criar `locaplay262_test` na 5449 e executar `output/card262_bench.py seed`; guardar snapshot com pg_dump. Para cada rótulo, restaurar snapshot, iniciar `output/card262_bench.py api <rótulo>`, depois `load <rótulo>`; parar apenas API própria entre variantes. Rótulos `base*` usam função original; `candidate*` usam código atual. `output/card262_summarize.py base3 candidate1 base4 candidate2` consolida as evidências. Somente em nova janela exclusiva autorizada, com telemetria atualizada e guardas preservados.

## Limites, conflitos e encerramento

CONF-03/07 conferidos no contexto fornecido pelo coordenador: criação do app/docs, `/health` e heartbeat não foram alterados. `core/db.py`, `config.py`, serviço e router de manutenção não foram alterados. Harness/relatórios em `output/` são novos artefatos de medição; a investigação leu `core/deps.py::load_principal` para interpretar aquisições síncronas, sem alterar autenticação. A consulta de manutenção continua fora de uma garantia atômica com a execução da rota, como já ocorria antes; operações de agendamento continuam usando seus locks e validações transacionais.

Ensaios curtos em um processo e dados simulados não demonstram capacidade de produção, carga sustentada, múltiplos workers ou hardware real. Sem regressivo centralizado, CI, push, PR, deploy, migração de produção ou aprovação própria. Área sensível: revisão independente e aprovação humana seguem pendentes no fluxo do coordenador; etiquetar PR como `sensivel` quando ele for aberto pelo responsável.

API própria encerrada, cluster parado e removido do caminho ativo para a Lixeira do Windows (caminho absoluto verificado); portas 5449/8029 sem listener. Dump/manifest sintéticos de preparação removidos. Janela pronta para liberação ao AGY.
