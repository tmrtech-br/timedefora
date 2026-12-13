# Card #315 — índice da fila AUD-0031

Área sensível: revisão independente, QA e aprovação humana pendentes. Este documento
descreve a aplicação futura pelo coordenador; o executor somente validou em PostgreSQL
18 descartável, escutando em `127.0.0.1:55498`. Não houve aplicação em produção.

## Contrato do runner

`app/migrate.py`, funções `_files` e `migrate`, ordena lexicalmente arquivos
`backend/migrations/NNN_*.sql` (três dígitos). A próxima versão nesta base é
`104_notification_delivery_due_index.sql`; criar novos arquivos, nunca editar uma
migration aplicada. Cada arquivo tem sua própria transação, incluindo o registro
de nome e SHA-256 em `public.schema_migrations`. Checksum divergente aborta a execução.
O advisory lock de sessão `1052099` serializa runners; não impede escritas da aplicação.
Uma falha desfaz o arquivo atual; arquivos anteriores já confirmados permanecem.

O comando, a partir de `backend`, é `python -m app.migrate`; `--status` apenas lista
arquivos aplicados/pendentes (exige que `schema_migrations` já exista). A conexão usa
`settings.database_url`, configurada externamente, sem credencial neste documento.
Não há suporte a migrations fora de transação: `CREATE INDEX CONCURRENTLY` falharia.
Não foi alterado o runner. `app/main.py:lifespan` abre o pool e inicia o worker,
sem migrar. `scripts/ops/Iniciar-Api.ps1` consulta somente `--status`; iniciar a API
não aplica o índice. README descreve aplicação manual separada.

## Índice e bloqueio

`deliveries_due_idx` indexa `next_attempt_at` com predicado
`status IN ('pending','failed','sending')`. O predicado cobre tanto o claim quanto
a recuperação de `sending` esgotado. O B-tree atende prazo e ordenação; os demais
filtros são avaliados sobre as poucas entregas ativas. O índice antigo
`deliveries_pending_idx` fica redundante (mesma coluna, predicado subconjunto do
novo), mas é preservado para facilitar rollback. Sua remoção pode ser avaliada em
card futuro após observação, sem remoção neste card. Nenhuma coluna, tabela, dado ou consulta
de negócio foi alterada. Com grande backlog ativo, o custo ainda depende do número
de entradas ativas; os números abaixo representam maioria histórica `sent`.

`CREATE INDEX IF NOT EXISTS` comum adquire `SHARE` na tabela e bloqueia
INSERT/UPDATE/DELETE até o commit, permitindo SELECT. A espera por transações
existentes pode superar o tempo de construção; não é possível garantir o tempo em
produção a partir de uma amostra sintética. O runner confirma imediatamente após
registrar o checksum. Preferir janela de baixo uso e timeout curto para falhar
sem aguardar indefinidamente. A própria 104 executa `SET LOCAL lock_timeout = '2s'`
e `SET LOCAL statement_timeout = '30s'` antes de criar o índice; os limites valem
somente na transação e não dependem de parâmetros de conexão aceitos pelo pooler.
A opção comum foi determinada pelo coordenador para
manter o contrato transacional e evitar mudança do runner.

## Aplicação futura pelo coordenador

1. Após revisão, QA e aprovação humana, conferir a versão do código e executar
   `python -m app.migrate --status` no ambiente autorizado. O comando aplica **todas**
   as pendentes: interromper se houver versões inesperadas além da 104.
2. Conferir por `pg_indexes` se um índice homônimo já existe e tem exatamente a
   definição esperada. `IF NOT EXISTS` não valida a definição de índice homônimo.
3. Conferir os dois `SET LOCAL` no início da 104: espera de lock de 2 s e execução
   de statement de 30 s. São enviados pelo próprio runner dentro da transação,
   inclusive através do pooler; limitam espera e execução, sem prometer ausência
   de bloqueio. Não requer configuração adicional da conexão.
4. De `backend`, executar `python -m app.migrate`. Timeout/erro desfaz o índice e
   o registro da 104; investigar e reagendar, sem reiniciar serviços. Os limites
   locais são revertidos automaticamente no commit ou rollback.
5. Verificar `--status`, checksum e `pg_index.indisvalid` para
   `public.deliveries_due_idx`; conferir definição em `pg_indexes`. Não exige deploy
   ou reinício para o planner poder usar o índice. Plano real depende das estatísticas
   e da distribuição real; não executar benchmark nem testes sintéticos em produção.

Rollback documentado (execução pelo coordenador em janela autorizada):
Executar numa transação explícita na mesma conexão administrativa autorizada:

```sql
begin;
set local lock_timeout = '2s';
set local statement_timeout = '30s';
drop index if exists public.deliveries_due_idx;
commit;
```

Pode exigir lock incompatível com atividade concorrente. Preserva dados e o índice
antigo. O runner não tem downgrade: não apagar nem modificar histórico/checksum.
A 104 continua registrada após o DROP; `python -m app.migrate` **não a reaplica**.
Para recriar após rollback, o coordenador deve executar manualmente o SQL da 104
em transação explícita (`BEGIN`, os dois `SET LOCAL`, `CREATE INDEX IF NOT EXISTS`
e `COMMIT`), mantendo o registro original. Em caso de erro, executar `ROLLBACK` e
reagendar. Não alterar o arquivo aplicado nem apagar a linha de `schema_migrations`.

## Ressalvas baixas da revisão

O retry administrativo foi mantido: linha com recibo é reconciliada para `sent`
sem reenviar. Restringir o endpoint a `failed` altera o contrato e pode afetar
clientes; apagar recibo para forçar envio causaria risco de duplicação. Decisão
de produto fica com o coordenador; nenhuma reestruturação do envio neste card.
Lote lento e conexão retida durante HTTP também permanecem conforme revisão.

O log agora conserva arquivo (somente basename), linha e função dos frames do
traceback, além do tipo da exceção e ID da entrega. Não inclui mensagem da exceção,
código-fonte, caminhos absolutos ou variáveis locais. `last_error` e fluxo de envio
permanecem iguais. Teste novo falhou antes por ausência dos frames e passou depois.

## Reprodução e evidência

Python existente: `E:/LocadoraOnline/_envs/agent-win313/Scripts/python.exe`.
Definir `TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:55498/card315_test`.
Executar de `backend`:

```text
python -m pytest tests/test_card315_delivery_index.py -q -s --tb=short
python -m pytest tests/test_notificacoes.py tests/test_recuperacao.py tests/test_repasses.py tests/test_aud0014_payout_identity.py tests/test_account_deletion.py tests/test_aud0031_delivery_recovery.py tests/test_recovery_queues.py -q --tb=short
python -m pytest unit_tests/test_account_deletion.py unit_tests/test_profile_recovery_f4_unit.py unit_tests/test_voluntary_end_recovery.py -q --tb=short
```

O teste de migration usa `TEST_DATABASE_URL` e a validação de segurança do conftest
(host local/socket e nome contendo `test`), sem exigir porta fixa. Está em
`backend/tests/test_card315_delivery_index.py`, incluído automaticamente no shard de
integração do CI, que fornece Postgres descartável e usuário com permissão de criar
banco. A porta 55498 é apenas a usada nesta validação local. O teste cria e remove
o banco exclusivo `card315_index_test`. Aplica o runner completo
em banco novo duas vezes; clona os tipos/defaults reais sem triggers/FKs, popula
300.000 linhas sintéticas (299.988 `sent`, 4 de cada status ativo), mantém o índice
antigo e compara as consultas completas com `FOR UPDATE SKIP LOCKED`, sem desativar
Seq Scan ou forçar planner. Executa cinco EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)
por consulta antes/depois, registra mediana e um plano completo. Aplica 104 pelo
runner com dados, prova rollback limpo por timeout com writer concorrente, reaplica
após liberar o writer, repete runner e SQL, verifica os dois SET LOCAL antes do
CREATE e sua reversão após commit, prova SHARE lock com outra conexão e testa
rollback duas vezes, preservando linhas e índice anterior. O tempo puro de criação
é medido separadamente do custo do runner; a prova de bloqueio mantém uma transação
aberta intencionalmente após a construção, apenas no banco descartável.

Medição em 13/12/2026, PostgreSQL 18 local, cinco execuções por consulta, 300 mil
linhas (sem extrapolar para o hardware/carga de produção):

| Consulta | Antes (mediana ms) | Depois (mediana ms) | Plano |
|---|---:|---:|---|
| Recuperação esgotada | 34,761 | 0,030 | Seq Scan → Index Scan deliveries_due_idx |
| Claim | 47,631 | 0,034 | Seq Scan → Index Scan deliveries_due_idx |
| Total por ciclo | 82,392 | 0,064 | Sem ordenação adicional após índice |

Construção pura: **66,823 ms**. Aplicação completa da 104 pelo runner: **300,748 ms**
(inclui conexão, lock consultivo e leitura/checksums do histórico; não equivale a
tempo de bloqueio da tabela). `ShareLock` confirmado em `pg_locks`, leitura concorrente
permitida e UPDATE concorrente recusado pelo `lock_timeout=100ms`. O lock real em
produção depende de volume, I/O e concorrência; numa tabela pequena espera-se menos
trabalho de construção, sem garantia numérica. O índice só contém as 12 linhas ativas
da amostra, mas sua criação ainda lê todas as 300 mil linhas.

Evidências locais (ignoradas pelo Git): `output/card315-explain.txt` contém os planos
completos e tempos; `output/card315-before.txt` registra a ausência inicial da migration;
`output/card315-log-before.txt` demonstra a falha do novo teste de traceback antes da
correção. Teste de migration/planos/locks: **1 passed**; unitários relacionados:
**22 passed**, em `output/card315-unit.txt`.

Suítes de integração listadas acima: **122 passed**, em 206,04 s,
`output/card315-suites.txt`; inclui o novo teste de frames sem mensagem sensível.
Único aviso: depreciação preexistente Starlette/httpx. Total: **145 passed**.
Sem dependências novas, testes em produção, envio real de e-mail, porta 8000,
alteração do runner ou reinício de serviços. PostgreSQL descartável encerrado ao
final da validação. Revisão Claude, QA AGY, CI e aplicação em produção permanecem
com o coordenador; nenhum PR aberto pelo executor.

### Validação das ressalvas da revisão

Na rodada posterior aos `SET LOCAL`, as suítes de integração acima mais
`tests/test_card315_delivery_index.py` passaram juntas: **123 passed**, nenhum skip,
267,56 s (`output/card315-review-suites.txt`). Os 22 unitários relacionados passaram
novamente (`output/card315-review-unit.txt`): **145 passed** no total. O teste da
migration falhou antes do ajuste por ausência dos `SET LOCAL`
(`output/card315-review-before.txt`) e passou após a correção, incluindo writer
concorrente, ausência de índice/registro após timeout, aplicação normal após liberar
o lock e restauração dos timeouts após commit. A cobertura agora integra os shards
regulares do CI; a execução remota do CI continua pendente do coordenador.
