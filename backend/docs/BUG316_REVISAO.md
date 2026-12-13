# Card #316 — ajustes da revisão independente

Base da revisão: commit `15a8986`, relatório do coordenador em
`E:/LocadoraOnline/_orchestrator/reports/revisao_bug316.md`.

## M1 — versões em lote

`game_offerings.offer_cache_keys` consulta todos os jogos da resposta com
`a.game_id = any(%s::uuid[])` em uma única consulta. A home e o catálogo passam a
chave correspondente a `catalog.card`; uma chave vazia continua sendo um resultado
válido e não provoca consulta individual. O detalhe compartilha a mesma chave
entre o card e `scheduling.availability_summary`, reduzindo duas revalidações a uma.
Chamadores isolados mantêm a revalidação individual como fallback.

As versões vêm do PostgreSQL em cada request, preservando invalidação entre
processos, baixas lógicas, exclusão de console, revinculação e expiração de janela.
Não há snapshot compartilhado entre requests nem dependência exclusiva do TTL.
Vínculos `pending_review` também participam da chave (B2).

O teste `test_cache_version_queries_are_batched_for_one_and_thirteen_games` conta
queries reais de `psycopg.Connection.execute`, aquece o cache e compara respostas
com um e treze jogos. Inclui doze anúncios editoriais sem vínculo, comprovando
que a chave vazia não produz consultas adicionais por card.

| Medida em cache hit | Antes (13 jogos) | Depois (13 jogos) |
| --- | ---: | ---: |
| Queries de versão por home/catalogo | 13 | 1 |
| Queries de versão por detalhe | 2 | 1 |
| Queries totais da home | 28* | 16 |
| Queries totais do catálogo | 21* | 9 |

Os totais medidos depois são **16/16** para a home e **9/9** para o catálogo ao
comparar **1/13 jogos**. O teste exige igualdade do total, além de exatamente uma
consulta de versões. As treze consultas do caminho individual anterior também
são contadas diretamente no banco no mesmo teste; os totais anteriores marcados
com asterisco são derivados da diferença de doze consultas, não de execução do
endpoint antigo. Queries não relacionadas à revalidação não foram alteradas.

## M2 — CT-08 dedicado

`test_ct08_active_usage_blocks_delete_and_legacy_removal_only_hides_offer` cobre
exclusão de console e remoção de vínculo. Cria reserva ativa, sessão ativa,
pagamento aprovado e evento de pagamento, além de reserva histórica concluída,
sessão encerrada e pagamento histórico.

Primeiro exige **409** na exclusão pela API, preservando a proteção existente.
Depois simula uma baixa residual preexistente por SQL **somente no PostgreSQL
descartável**, pois a API deve impedir tal exclusão enquanto há uso ativo.
Confirma desaparecimento da home/listagem e **404** no detalhe, comparando todas
as colunas dos sete registros ativos/históricos antes e depois. Não pode surgir
reembolso nem solicitação de cancelamento silenciosa. Não foi alterada nenhuma
regra de exclusão, sessão, pagamento ou reserva para tornar esse cenário possível.

## B4 — contagem/listagem

`test_listing_count_and_page_slices_exclude_removed_offer` verifica quatro jogos
antes e três depois da remoção, ausência na busca por GTA, três cards na home e
fatias de duas entradas com tamanhos `[2, 1]`. A API não tem paginação no servidor;
as fatias documentam a paginação derivada da lista filtrada, sem introduzir um
novo contrato HTTP de contagem/paginação.

## B1 e B3 — somente documentação

- **B1:** `/me/favorites`/`add_favorite` ainda permite favoritar cadastro sem oferta
  pública. Isso não permite reserva. Nenhuma alteração no fluxo de favoritos.
- **B3:** jogo publicado sem vínculo válido fica fora da vitrine até existir uma
  oferta válida; o cadastro mestre permanece disponível para administração e
  histórico. Anúncios editoriais **Em breve** continuam públicos. A equipe
  administrativa deve conhecer essa diferença.

## Validação e limites

Execução exclusivamente no worktree `fix-bug316`, usando Python existente
`E:/LocadoraOnline/_envs/agent-win313/Scripts/python.exe` e PostgreSQL 18
descartável em `127.0.0.1:55502/bug316_test`, dados em `output/bug316-pg`.
Sem produção, Supabase, porta 8000, migration nova, dependência ou alteração de UI.

Comando em `backend`, com `TEST_DATABASE_URL` apontando ao banco descartável:

```text
python -m pytest tests/test_bug316_review.py tests/test_bug316_removed_offers.py tests/test_recognized_offerings.py tests/test_catalog_owner_display.py tests/test_bug_0093_performance.py tests/test_agenda.py tests/test_bug0096_queue_by_game.py tests/test_assignment_delete.py tests/test_catalog_ratings.py tests/test_mel0085_catalog_owner_filter.py tests/test_mel0125_catalog_queries.py tests/test_owner.py unit_tests/test_bug0092_daily_minutes.py unit_tests/test_bug_0093_pool_and_cache.py -q -s --tb=short
```

Resultado: **140 passaram**, um aviso já existente de depreciação
Starlette/httpx, em **209,59 s**. `git diff --check` passou.
Os stubs unitários de conexão foram adaptados para a revalidação compartilhada;
as verificações reais de invalidação e contagem permanecem na integração.
O uso de `xmin` continua podendo invalidar o cache mais cedo em atualizações
operacionais do console (B5); é seguro e não foi alterado neste ajuste.
Revisão independente, QA e aprovação humana seguem pendentes; nenhum PR ou
rótulo foi criado pelo executor.
