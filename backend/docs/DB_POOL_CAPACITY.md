# Esgotamento do Supavisor — fase 1 (16/12/2026)

Auditoria estática do incidente EMAXCONNSESSION, limite informado de 15 sessões.
Não houve conexão com banco, leitura de configuração real, restart ou migration.
Base: `docs/SUPABASE.md`, `CARD340_EGRESS_BASELINE.md`,
`CARD340_SETTINGS_SNAPSHOT.md` e `conf07-health.md`. Contagens abaixo são tetos
do código, não medição da topologia em produção.

## Pontos de abertura e empréstimo

Não há SQLAlchemy, SessionLocal, asyncpg ou engines duplicados. Há dois singletons
psycopg por interpretador, inicializados sob RLock em `core/db.py`.

| Ponto / função | Recurso e teto por processo | Configurador / duração |
|---|---|---|
| `core/db.py:_get_pool` | principal: mínimo 1, máximo 10 | `Settings.DB_POOL_MAX_SIZE`; API, jobs, threads compartilham |
| `core/db.py:get_heartbeat_pool` | reserva: mínimo 1, máximo 2 | `DB_HEARTBEAT_POOL_MAX_SIZE`; criação lazy |
| `core/db.py:tx` | empréstimo principal ou reserva, sem pool adicional | `with connection` + `transaction`, devolução/rollback inclusive em exceção |
| `routers/play.py:agent_heartbeat` | reserva, até 2 já contabilizadas | `tx(heartbeat=True)`; restante dos consumidores de `tx` usa principal |
| `main.py:lifespan`, `_maintenance_status`, `_health_diagnostics` | principal, sem vagas adicionais | inicialização, probe de manutenção e SELECT 1 |
| `core/deps.py:load_principal` | principal | leitura/autenticação; contexto fecha antes do retorno |
| `core/security.py:rate_limit` | principal | autocommit independente |
| `services/auth.py:login` | principal | consulta inicial em contexto, devolvida antes da verificação de senha |
| `services/email_provider.py:send_email` | principal | apenas provider dev; pode ser aninhado com `tx` |
| `services/notifications.py:process_deliveries` | principal | `tx` na entrega e conexão direta para persistir falha |
| `worker.py:_tick_lock`, `tick` | principal compartilhado se embutido; até 10 se processo separado | 1 conexão retida durante todo o tick + transações das etapas |
| `diagnostic_worker.py`, `services/console_reconnect.py`, `services/spectator_transport.py` | principal do processo do worker | threads; console-status tem executor de 4 threads; não multiplicam o teto |
| `services/title_catalog.py:_sync_lock`, `PostgresStore`, jobs de nomes/sync semanal | principal | 1 conexão de lock durante sync externo + transações curtas; executor/daemon compartilham |
| `app/seed.py` | principal próprio, até 10 | ferramenta manual, não executar junto ao tráfego; não executada nesta fase |
| `app/migrate.py:migrate`, ramo `--status` | 1 direta por invocação; sem pool | `Settings.database_url`; contextos exclusivos entre os dois modos; não executados |
| `agent/painel/banco_worker.py:main` | 1 direta por subprocesso | `agent/painel/banco.py` monta URI 6543; connect_timeout=10, prepare_threshold=None |
| testes backend e `frontend/e2e/helpers/qa_db_helper.py` | diretas e pool isolado; até 2 diretas aninhadas no helper | DSNs de teste; não fazem parte do serviço; nunca apontar para produção |

Em todos os pools: timeout de espera anterior=30s, agora configurável, padrão=30s;
sem max_overflow (o máximo é absoluto), sem pool_recycle SQLAlchemy;
equivalente psycopg `max_lifetime=3600s` (com jitter), `max_idle=600s`,
`check=None` (sem pre_ping no checkout), reconnect_timeout=300s, 3 threads internas
de manutenção por pool, que não acrescentam conexões fora de max_size.
Conexões diretas não têm esses parâmetros de pool; connect_timeout ausente nas
migrations depende do ambiente/libpq. Nada disso foi alterado.

## Pico antes/depois e proposta de orçamento

Padrões preservados: API com worker embutido = **10+2=12 <15**, folga 3.
API + worker separado (só principal) = **12+10=22 >15**; limite conservador com
ambos os pools inicializados em dois processos = **24 >15**. Dois processos API
também dão 24. Cada migration/status direto acrescenta 1; cada seed concorrente,
até 10. O painel acrescenta 1 por subprocesso em 6543: não assumir que a capacidade
do backend Supabase é independente da sessão 5432 sem confirmação do coordenador.
Não existe pico global finito sem limitar número de processos/scripts.

**Depois, sem configurar: mesmos 12/22/24**. Não se promete resolver a saturação
apenas publicando este código. O orçamento de 13 é somente recomendação, não
um limite imposto pelo código nem confirmação da topologia real. Exemplo a
validar e autorizar pelo owner:

| Processo | DB_POOL_MAX_SIZE | DB_HEARTBEAT_POOL_MAX_SIZE | Reserva conservadora |
|---|---:|---:|---:|
| 1 API, worker embutido ou não | 6 | 1 | 7 |
| no máximo 1 worker separado, se necessário | 4 | 1 | 5 |
| no máximo 1 cliente operacional direto | — | — | 1 |
| Total planejado | | | **13 <15**, folga 2 |

Sem worker separado, total proposto 8 com cliente operacional. Não rodar seed,
migration ou sobrepor processos antigos/novos nesse orçamento. Dimensionamento
não é validado globalmente pelo código: quem aplicar deve inventariar os processos reais,
clientes externos e eventual sobreposição no rollout. `DB_POOLER_LIMIT` existente
é diagnóstico, não altera Supavisor nem impõe limite distribuído.

## Configuração opt-in e fechamento

`DB_POOL_TIMEOUT=0.5`, `DB_HEARTBEAT_POOL_TIMEOUT=0.2` reduzem somente espera
por checkout; aceitam número finito positivo. Valores inválidos (inclusive zero,
negativos, NaN, infinito e texto) usam o padrão de 30s com WARNING que identifica
somente a chave, sem registrar o valor ou a exceção; não impedem importar Settings.
Não foram introduzidas configurações inteiras nesta fase; os limites inteiros
preexistentes permanecem com seu comportamento anterior.
Não são timeout de SQL/HTTP externo
e não cancelam transações em execução. Limites de tamanho existentes têm piso
2 no principal e 1 na reserva; crescimento até max_size, sem overflow adicional.
`DB_POOL_HTTP_503=true` traduz PoolTimeout para HTTP 503 com código
`db_pool_exhausted`, mensagem pt-BR, Retry-After=1 e CORS; cobre rotas e falhas
de checkout na autenticação/manutenção do middleware. Padrão false mantém 500.
Erros de banco capturados e traduzidos por serviços continuam sob seus contratos;
health mantém seu contrato de degradação. Não há retry automático de escrita.

`DB_POOL_METRICS=true` e logger `locaplay.db_pool` em INFO, destino local com
rotação: amostra no checkout/timeout, no máximo 1 registro/30s/pool/processo;
PID, nome fixo, tamanho, livres, ocupadas/ou abrindo (estimativa), esperando,
máximo, latência e erros acumulados. Não há SQL, DSN, usuário nem tráfego extra.
Não é sampler periódico: sem checkout não há emissão. Os stats existentes em
`services/db_connections.py` continuam disponíveis sob autorização administrativa.

Não se identificou conexão emprestada sem contexto nos pontos listados. Riscos
de retenção, não prova de vazamento: `_tick_lock` e `_sync_lock` mantêm conexão
durante trabalho externo; notificações enviam SMTP/HTTP dentro de transação;
provider dev pode pedir outra conexão enquanto a primeira está retida. Threads
concorrentes e processos antigos amplificam pressão. Não houve alteração dessas
travas/regras nesta fase. Lifespan agora fecha pools em finally mesmo quando o
corpo falha; worker standalone fecha ao sair. Testes cobrem devolução/rollback e
ações after_commit não executadas em falha. Não se confirma causa raiz do incidente
histórico apenas com leitura estática.

## Porta 6543 e validação pelo coordenador

Não trocar a URI: locks de sessão em `worker.py:_tick_lock`,
`services/title_catalog.py:_sync_lock` e `migrate.py:migrate` precisam da mesma
sessão física entre comandos. Impedem mudança global para modo transacional.
Prepared statements já estão desabilitados (`prepare_threshold=None`).
`set_config(..., true)` e `pg_advisory_xact_lock[_shared]` em `tx` são locais à
transação; não são os bloqueadores. Não se encontraram LISTEN/NOTIFY, SET de
sessão ou tabelas temporárias no código da aplicação auditado. Revisar também
scripts externos/extensões antes de qualquer decisão futura.

Validação offline: `python -m pytest unit_tests/test_db_pool_capacity.py
unit_tests/test_bug_0093_pool_and_cache.py -q` em backend. Testes não abrem banco.
Reprodução contra `main.py` original do HEAD: 4 falhas (três respostas 500 em
vez de 503 e ausência de fechamento no lifespan com exceção); arquivo restaurado
depois da reprodução. Com a correção, 92 testes passaram incluindo os arquivos
`test_public_health`, `test_maintenance_probe`, `test_aud0030_worker` e
`test_title_catalog`. Ambiente local isolado: Python 3.14, psycopg 3.3.10,
psycopg-pool 3.3.4; CI confirma as versões/plataforma do projeto.
Em ambiente isolado de staging, com DSN confirmada e orçamento acima: coordenador
deve usar no máximo 4 clientes por 30s, leituras do catálogo e heartbeat sintético
sem console físico; medir p95, erros e stats dos dois pools. Segurar todas as
conexões de um pool no harness isolado deve produzir 503 próximo ao timeout e
liberá-las deve recuperar sem restart; a reserva deve continuar respondendo
quando somente o principal estiver ocupado. Conferir teto por PID e total <=13,
ausência de EMAXCONNSESSION e retorno das conexões após exceções. Carga e validação
real não foram executadas. Produção/configuração real só com aprovação do owner.

Rollback: remover flags novas (timeouts voltam a 30s, 503/métrica desligados) e
restaurar limites anteriores apenas após reavaliar orçamento. Reverter código
não requer alteração de schema. Qualquer reinício/publicação cabe ao coordenador.

## Transações presas em "idle in transaction" (card 401)

Incidente de 18/12/2026: três conexões ficaram 11-12 min em `idle in transaction`
(`ClientRead`) segurando locks; o pool (max_size=6) esgotou e o site respondeu 503/500.
A thread dona da conexão parou no meio do handler e nada no banco limitava isso.

- `tx()` aplica por transação (`set_config(..., true)` = `SET LOCAL`, no mesmo SELECT
  da barreira, sem ida extra ao banco e compatível com pooler em modo transação):
  `idle_in_transaction_session_timeout` (`DB_TX_IDLE_TIMEOUT_MS`, padrão 60000) e
  `lock_timeout` (`DB_TX_LOCK_TIMEOUT_MS`, padrão 15000). `0` desliga. Jobs legitimamente
  longos usam `tx(idle_timeout_ms=..., lock_timeout_ms=...)`. 
  O limite por transação vale depois do primeiro SELECT; a janela entre o `BEGIN` e esse
  SELECT é coberta pela migration 109, que fixa `idle_in_transaction_session_timeout=5min`
  na role das migrations (novas sessões; ver `migrations/109_*.md`, rollback incluso).
  `lock_timeout` não é fixado na role porque migrations esperam locks legitimamente.
  O `ALTER ROLE` é cluster-wide (todos os bancos da role). Erros dele viram `NOTICE`.
- **A espera pela barreira advisory (`pg_advisory_xact_lock[_shared](1052026)`, primeiro statement de
  `tx()`) NÃO é limitada por `lock_timeout`**: o limite só vale a partir do statement seguinte da mesma
  transação. A exclusão de conta (`exclusive_lifecycle`) segue esperando as transações compartilhadas
  terminarem; o que as encerra por ociosidade é o timeout de ociosidade, não o `lock_timeout`.
- `lock_timeout` de 15 s: todas as esperas de lock do app são de linha/advisory curtas (reserva, console,
  `operational_leases`/680205, `account_deletion`/8162026); nenhuma segura o lock por >15 s (o `statement_timeout`
  do pooler já cortava antes). Estourado, vira 503 `retry_later` (handler global).
- `owner_payouts.dispatch` chama o provedor em loop dentro de uma transação: o worker usa
  `tx(idle_timeout_ms=0)` para não perder o registro de um envio já feito (reenvio = pagamento duplicado).
  Qualquer nova transação com chamada externa deve fazer o mesmo ou, melhor, sair da transação antes.
- Erros `LockNotAvailable`, `IdleInTransactionSessionTimeout`, `QueryCanceled` e `OperationalError`
  viram `503 {code: retry_later}` com `Retry-After: 1` no handler global (`main.py: db_busy_error`).
- `DB_TX_SLOW_LOG_SECONDS` (padrão 20, `0` desliga): transação aberta além do limite gera
  um log único com `handler=módulo:função:linha`, rota (modelo, ex. `POST /sessions/{sid}/end`),
  `request_id` e nome da thread. Sem SQL, IP, usuário ou URL real.
- Checkout aninhado (pedir 2ª conexão com uma em mãos, risco de espera circular com pool
  pequeno) é registrado uma vez por local no logger `app.core.db_pool`. Quando aparecer,
  mover a segunda consulta para fora da transação ou reutilizar `conn`.
- `load_principal`, `mp_webhook` e `upload_avatar` deixaram de usar o pool direto no event
  loop (`run_in_threadpool`); antes, pool cheio congelava o servidor inteiro por até
  `DB_POOL_TIMEOUT`.
- `THREADPOOL_MAX_THREADS` (padrão 0 = padrão do anyio, 40): opcional; só ligar depois de
  medir, pois também limita rotas sem banco.

Quando o servidor encerra a sessão por timeout, a próxima instrução da thread falha com
`psycopg.errors.IdleInTransactionSessionTimeout` (500 pontual), a conexão é descartada e o
pool recria outra. Teste: `backend/unit_tests/test_tx_idle_leak_postgres.py`.

Referências: [psycopg pool](https://www.psycopg.org/psycopg3/docs/api/pool.html),
[Supabase conexões](https://supabase.com/docs/guides/database/connecting-to-postgres).
