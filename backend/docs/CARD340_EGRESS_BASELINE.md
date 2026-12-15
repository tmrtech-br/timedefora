# Card 340 — PR A: baseline local de tráfego PostgreSQL

Este PR mede; não reduz consultas nem altera configuração salva, autenticação,
checkout, filas, intervalos ou locks. PR B e demais mitigações não fazem parte dele.
O owner confirmou que os 6,068 GB uncached do ciclo 27/11–27/12/2026 pertencem
integralmente ao projeto txkqoebezwvseekhbotl; cached é 0,007 GB. A instrumentação
não recupera bytes históricos e não declara os 6,068 GB reconciliados.

## Ativação e rollback

Desativada por padrão (`DB_EGRESS_METRICS=false`). Para coleta autorizada, configurar
`DB_EGRESS_METRICS=true` no ambiente da API/workers e configurar o logger
`locaplay.db_egress` em INFO com destino **local** e rotação. O launcher atual da API
não configura esse logger: só mudar a variável não garante a captura dos registros.
Exemplo mínimo para **processo isolado de teste**, executado a partir de backend
com DATABASE_URL de teste já validada (não é comando de rollout):

```python
import logging
import logging.handlers
import uvicorn

logger = logging.getLogger('locaplay.db_egress')
logger.setLevel(logging.INFO)
handler = logging.handlers.RotatingFileHandler(
    'db-egress.log', maxBytes=10_000_000, backupCount=5, encoding='utf-8')
handler.setFormatter(logging.Formatter('%(asctime)s %(message)s'))
logger.addHandler(handler)
logger.propagate = False
uvicorn.run('app.main:app', host='127.0.0.1', port=18000)
```

Definir `DB_EGRESS_METRICS=true` antes de importar a aplicação. Ajustar retenção ao período
do baseline e guardar todos os arquivos rotacionados necessários. Os coletores
remotos não devem ser destinos desse logger.
Fazer isso em ambiente isolado primeiro. Publicação, alteração do launcher e reinício
de produção continuam sob responsabilidade/autorização do coordenador/owner.
Este PR não modifica o launcher nem adiciona endpoint de métricas.

Rollback: desativar a variável no próximo ciclo de operação autorizado ou reverter o
commit. Não há schema, dependência nova de runtime, objeto remoto ou dado a desfazer.
Uma alteração da variável de ambiente exige novo processo; o PR não reinicia serviços.

## O que é contado

`backend/app/core/db_egress.py` instala subclasses síncronas de Connection/Cursor
nos dois pools existentes (geral e heartbeat), preservando autocommit, row_factory
e prepare_threshold=None. Não adiciona consulta nem modifica parâmetros/SQL.
Os hooks privados `_results` e `_exec_command` são necessários para observar os
resultados completos já recebidos e BEGIN/COMMIT/ROLLBACK/SAVEPOINT, sem depender de
fetchone/fetchall. Sua compatibilidade deve ser testada em upgrades do psycopg.

- `calls`: execuções de cursor tentadas; executemany conta os itens consumidos uma
  única vez, sem materializar a sequência. Controles de transação têm contador próprio.
- `rows_received`: linhas no resultado do driver, inclusive RETURNING e linhas que
  o chamador não chegou a consumir. `rows_affected` registra comandos sem resultado;
  executemany sem RETURNING usa o rowcount cumulativo do driver.
- `payload_bytes_sampled`: soma exata dos comprimentos dos valores amostrados no
  formato recebido pelo driver. NULL contribui zero. Não representa a resposta inteira.
- `payload_bytes_estimate`: extrapolação do comprimento médio amostrado para o
  total de células de cada resultado. A largura média pode ser calculada dividindo
  esse campo por rows_received. Resultados pequenos são medidos integralmente.
- `result_protocol_bytes_estimate`: payload estimado mais enquadramento PostgreSQL
  v3 de RowDescription/DataRow/CommandComplete. O baseline acrescenta 6 bytes de
  ReadyForQuery por ciclo estimado. Não inclui TCP/TLS, ParseComplete/BindComplete,
  notices/errors, startup/auth, keepalives, manutenção de prepared statements ou COPY.
- `command_cycles`: um ciclo por execute/executemany e por comando interno da
  conexão. É o proxy de round-trips exibido pelo baseline. Em executemany/pipeline
  um ciclo pode envolver várias trocas; preparação, cursores nomeados, COPY e
  streaming também não são capturados integralmente. **Não é round-trip físico.**
- `transactions_started` conta BEGIN enviado pelo gerenciador do driver;
  `transaction_commands` inclui BEGIN/COMMIT/ROLLBACK/SAVEPOINT/RELEASE. SQL manual
  de transação enviado via cursor aparece em calls, sem inferência sobre seu texto.
- `errors` e `measurement_errors` não contêm mensagens. Uma falha de medição/log
  não substitui o resultado nem a exceção da operação original.

O psycopg/libpq usado não expõe contador público de bytes recebidos no socket ou de
round-trips físicos. O script retorna `wire_bytes_received=null` e
`physical_round_trips=null`, em vez de inventar medição. Não usar PQtrace: expõe
consultas/valores e teria custo/risco inadequado.

## Atribuição, limites e custo

Cada registro JSON `db_egress` contém somente contadores, versão, PID, janela,
timestamp UTC, operação e local do código. HTTP usa método e **modelo cadastrado**
da rota; 404/bloqueio antes do roteamento usa `http.<unmatched>`. Não registra URL
real, query string, IP, ator, headers, parâmetros, SQL/fingerprint, nomes/valores
de colunas ou IDs. Os valores temporários de get_value só têm comprimento medido;
não há decoding, serialização, hash, persistência ou log de seu conteúdo.

Operações: HTTP; worker.scheduler (um tick); worker.diagnostics (uma tentativa);
worker.console_status; worker.console_fetch; worker.spectator_revocations;
worker.psapp_inventory; background.unscoped para os demais/escopos já encerrados.
As funções decoradas conservam retorno, assinatura e exceções. Atividades com
escopo próprio não são somadas novamente ao escopo pai.

ContextVar contém estado por operação; o threadpool HTTP propaga o contexto e a
agregação compartilhada usa lock. Threads independentes de inventário e console
recebem nomes fixos próprios. Não há threads/timers de telemetria novos.

Amostra determinística distribuída entre início/fim de no máximo **4 linhas × 8
colunas por resultado**. Isso limita chamadas de medição, mas uma célula grande
continua podendo exigir cópia temporária grande do libpq; avaliar p95/custo em
ambiente isolado antes de ativar continuamente. Amostra não uniforme de valores
pode subestimar/superestimar blobs e JSON. Campos sampled_cells/returned_cells
tornam explícita a cobertura. O processamento dos metadados é O(colunas).

Limites: 64 locais por operação + overflow; 256 pares operação/local por janela
do processo + overflow. Overflow conserva contadores e perde detalhamento.
Agregação em memória; emissão oportunista a cada 60 s, até 257 registros/janela.
Shutdown normal faz flush parcial; encerramento abrupto perde a janela ainda não
emitida e operações em andamento. Logger sem INFO, rotação descartada ou falha de
I/O também cria lacuna. Não comparar um intervalo incompleto com o Usage inteiro.
Dados são locais, sem envio ao Supabase nem automação de Usage/alertas.

## Procedimento de baseline e comparação

1. Em ambiente isolado, dados sintéticos e providers simulados, habilitar a coleta,
   configurar logger e registrar início/fim UTC, head_commit, dataset, duração,
   número de processos/abas/sessões, concorrência e flags. Não executar carga contra
   banco de produção, mesmo que a URL da API seja localhost.
2. Coletar cenário ocioso e cenários representativos com a mesma carga. Separar
   cache frio/quente. Guardar logs completos de todos os processos, incluindo o
   último flush; não contar o mesmo arquivo rotacionado duas vezes.
3. Executar o script offline (só stdlib, não conecta à rede/banco):

   ```powershell
   python scripts/egress_baseline.py depois.log --before antes.log
   python scripts/egress_baseline.py processo1.log processo2.log --usage-start-gb 6.068 --usage-end-gb 6.168 --days 1
   ```

   Os valores do segundo exemplo são ilustrativos, não coleta real. O JSON apresenta
   calls/round-trips estimados/transações por escopo e os 30 locais com maior payload
   estimado, antes/depois separadamente. Comparar calls/scope de operações idênticas,
   não totais de janelas com carga diferente. O script deduplica registros por
   processo/janela/timestamp/operação/local e informa registros inválidos descartados.
4. Para coleta operacional passiva após autorização, o owner fornece duas capturas
   do Usage **do mesmo projeto/ciclo**, nos limites do intervalo UTC dos logs, e
   decomposição Database/Shared Pooler/Storage/serviços. O script calcula delta real,
   GB/dia, projeção 30 dias e resíduo `Usage - protocolo estimado`. Um resíduo negativo
   é possível por erro amostral/janela e não significa crédito. Investigar o resíduo:
   todos os processos cobertos? outras ferramentas/backup/testes? logs perdidos?
   células fora da amostra? serviços não PostgreSQL? Jamais atribuir o resíduo a uma
   consulta sem evidência. Usage tem atraso/arredondamento: preferir vários dias.
5. O arquivo `scripts/sql/card340_egress_snapshot.sql` permite snapshots agregados
   somente leitura por operador autorizado. Guardar reset e deltas por queryid, sem
   SQL bruto. Não mistura os contadores com bytes faturados. Não foi executado por
   esta implementação. Não é necessário habilitar extensão ou fazer migração.

Para fechar os **6,068 GB históricos**, os contadores atuais sem medidas de rede
históricas não bastam. O artefato permite reconciliar novos intervalos e localizar
o que falta; requer correlação com Usage por serviço e logs históricos disponíveis.
O PR A não promete redução de egress; medir economia fica para PR B autorizado,
com o A já aprovado/concluído. Nenhum trabalho C/D/E/F foi feito.

## Alertas: pedido ao owner, sem automação

Solicitar acompanhamento no Usage em 50/75/90/100% de **5 GB uncached**:
2,5 / 3,75 / 4,5 / 5 GB, e separadamente para cached. O uncached já passou 100%.
Solicitar projeção e alvo operacional proposto de 4 GB/ciclo (20% de margem).
Não contratar plano, bloquear usuários nem consultar Usage automaticamente.

## Verificação e limites de evidência

Testes offline de privacidade, concorrência/contexto, erros, resultado preservado,
executemany, framing, escopos aninhados, overflow, deduplicação e dois pools;
regressões afetadas de middleware/manutenção, worker, inventário e leases.
Comando local (PYTHONPATH=backend, APP_ENV=test, DSN sentinela em loopback porta 1):
`python -m pytest -q backend/unit_tests/test_card340_egress.py backend/unit_tests/test_slow_request_logging.py backend/unit_tests/test_maintenance_probe.py backend/unit_tests/test_profile_worker_c1.py backend/unit_tests/test_aud0030_worker.py backend/unit_tests/test_psapp_inventory_unit.py backend/unit_tests/test_operational_lease_transport.py`.
Resultado após a revisão R1: **110 passaram**. O teste de reprodução demonstrou
oito falhas antes da correção; os casos de erro em `_site`, `_results`, `rowcount`
e contabilização agora preservam retorno/exceção original e avisam no máximo uma
vez por processo, sem mensagem da exceção. O caminho desligado também é testado
com getters de instrumentação que falhariam se fossem acessados.
Os três testes de contrato do driver em
`backend/tests/test_card340_egress_driver.py` usam PostgreSQL descartável protegido pelo
conftest; execução pendente no CI, sem PostgreSQL local disponível nesta sessão.
Microbenchmark sintético de 10.000 execuções em memória (psycopg 3.3.10): 1,774 µs
por escopo desativado, 28,974 µs ativado, mesmas 10.000 execuções em ambos. A
telemetria contou exatamente 10.000 calls e estimou 6.720.000 bytes de payload
(21 linhas × 2 colunas × 16 bytes × 10.000). Isso não mede impacto de produção,
rede nem redução de consultas. Evidência: `reports/card340_pr_a_local_validation.json`.
Não houve rollout/reinício, teste de produção, coleta passiva nova ou comparação
de bytes reais antes/depois neste PR. A baseline histórica é a auditoria da fase 1;
dados atualizados do owner acima substituem a dúvida sobre outros projetos.

Referências consultadas: [psycopg Connection](https://www.psycopg.org/psycopg3/docs/api/connections.html),
[libpq/PGresult](https://www.psycopg.org/psycopg3/docs/api/pq.html),
[Supabase Egress](https://supabase.com/docs/guides/platform/manage-your-usage/egress).
