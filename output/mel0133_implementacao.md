# MEL-0133 — etapa 2 integrada sob bloqueio de revisão

## Atualização: correções da revisão independente A1–A3 (12/12/2026)

Tarefa `task_0921d5eb6fd7`, despacho `ctx_2b813b84898d`, mesma sessão/worktree.
Base `4dd4570`; revisão lida em
`E:/LocadoraOnline/_orchestrator/reports/revisao_mel133_impl.md`.

**FATO — vermelho antes da correção:**

- A1: teste com duas transações e barreira após snapshot reproduziu reserva
  `spectator_broadcast_allowed=False` e nova sessão `True`.
- A2: divergência proposital reserva False/sessão True retornou autorização True.
- A3: 50 recibos de console indisponível impediram tentativa do próximo console;
  teste de contrato também identificou flush síncrono em `join`/`tick`.

**FATO — correções:**

- `sessions.py:prepare_session` relê e trava a reserva (`FOR UPDATE`) antes de
  calcular/copiar a preferência. Opt-out já confirmado é copiado; opt-out
  concorrente espera o commit e encontra a sessão para atualizar. Não altera
  regra de cobrança, relógio ou política de consentimento.
- `spectator_authority.py:eligible` exige a conjunção das preferências da reserva
  do jogador e da sessão. Divergência é negada e mantém fallback de opt-out.
- Nova migration **101_spectator_outbox_retry.sql** (100 preservada): attempts,
  next_attempt_at e índice de recibos pendentes. Claims transacionais de dez
  segundos com `FOR UPDATE SKIP LOCKED`; nenhuma rede sob lock de linha.
- Falha adia os recibos do console em backoff exponencial de 2 até 300 s, evitando
  que seus peers ocupem todo o lote. Um consumidor que cair libera o claim pelo
  prazo, sem perder a revogação persistida.
- Cada passada admite no máximo quatro tentativas e para de iniciar novas após
  orçamento de 750 ms; timeout HTTP de cada tentativa de outbox é no máximo
  250 ms. Isso limita tentativas/timeout por fase de rede, **não é garantia de
  preempção de transação DB ou de duração absoluta de I/O síncrono**.
- `RevocationWorker` é thread dedicada com lifecycle do worker e poll de 500 ms.
  `join`, `tick` e callbacks HTTP só notificam por Event, sem envio ao agente.
  Com gate fechado a thread retorna sem consulta/envio. Rede lenta não ocupa o
  caminho do jogador nem o ciclo de agendamento; lease e corte no preparo continuam.

**FATO — verde nesta rodada (QA local descartável, sem WebRTC):**

| Suíte/comando | Resultado |
|---|---|
| `.venv/Scripts/python.exe -m unittest discover -s tests -p test_mel0133_database.py` com MEL0133_TEST_DSN | 10 passaram |
| `... -m unittest discover -s tests -p test_mel0133_transport.py` | 6 passaram |
| `... -m unittest discover -s tests -p test_mel0133_agent_http.py` | 2 passaram |
| `... -m pytest -q backend/tests/test_mel0133_spectator.py` com TEST_DATABASE_URL | 2 passaram, incluindo corrida real |
| `compileall` dos Python alterados e `git diff --check` | passaram |

Total: **20 testes passaram**, cobrindo divergência de preferência, serialização
da criação, starvation, backoff persistido, linha já travada, orçamento, rede fora
da transação, lifecycle dedicado e gates HTTP. Primeiro protótipo do teste A1
corrigiu suporte do proxy SQL a `psycopg.sql.Composed`; o vermelho citado acima
foi depois disso, por divergência real de dados, não por erro do teste.

Cluster QA exclusivo da worktree em `127.0.0.1:55439`, bancos
`mel0133_disposable_test` e `mel0133_schema_test`; 101 aplicada somente nesses
ambientes descartáveis, inclusive via cadeia real de migrations. Sem mudança em
produção/8000, ConsoleAgent real ou hardware. Cluster encerrado ao fim da rodada.

**Pendências preservadas:** ambos `REVIEW_APPROVED=False`; nenhum teste/carga
WebRTC executado nesta rodada. Outros achados da revisão (lease/handshake, OCR,
permissões críticas, attempt_id repetido, retenção, CI e decisões jurídicas) não
foram ampliados para este escopo. Não aplicar 099/100/101 em produção sem owner;
revisão independente continua necessária, sem aprovação do próprio trabalho.

---

12/12/2026. Worktree `mel133-impl`, branch `orca/mel133-impl`.
Base desta rodada: `0cd6a5937fae4c5dcda6ef41072f82fec95bc66f`.
Sessão `orca_session_id:1b8725ff-317d-4bb0-af19-03ce15fbe96c`;
tarefa `task_21554afa810c`, despacho `ctx_6f79625add23`.

**Regra vigente do owner:** flag global configurada ligada; preferência do jogador
marcada por padrão, alterável somente pelo dono da reserva. Opt-out persiste na
reserva/sessão, com fallback na transmissão pública cadastrada para o jogo.
**LGPD/termos PlayStation pendentes**, especialmente opt-out. Revisão independente
e humana obrigatórias; nenhuma aprovação do próprio trabalho.

## FATO — autoridade distribuída e banco

`backend/app/services/spectator_authority.py:eligible/issue/validate` resolve no
servidor reserva/fila confirmada, usuário ativo, mesmo jogo e aparelho físico da
sessão ativa. Nega no início da própria reserva, durante preparo, ao jogador da
própria sessão, a conta suspensa/excluída e sem allowlist/flag. A fila é a reserva
real, não sua posição recalculável. Revalida preferência, geração, prazo e escopo
em toda oferta/renovação; não aceita console/sessão enviados pelo navegador.

Token opaco de 32 bytes aleatórios, somente hash SHA-256 no banco, TTL até 60 s
limitado pelo fim da sessão. Não usa `session_input_tokens` nem concede controles.
Locks de usuário/aparelho serializam cap por console e concessão única por usuário;
intervalo mínimo de dez segundos entre emissões. Tentativa imutável identifica peer:
fechamento antecipado cria tombstone, emissão atrasada não reabre e close antigo
não revoga nova tentativa.

`backend/migrations/100_spectator_grants.sql`: tabelas `spectator_attempts`,
`spectator_grants` e outbox `spectator_revocations`, RLS e sem permissão pública.
Triggers revogam por mudança da reserva, jogador/espectador, sessão/geração,
configuração, aparelho ou preparo. Preferência permanece na 099. **099/100 aplicadas
somente em QA descartável**, nunca em produção.

`spectator_transport.py:offer/renew` usa autorização em transação, rede fora dela,
revalidação no retorno e close do peer revogado. Outbox enviado após opt-out/close,
antes do preparo no join e pelo worker; falha mantém recibo pendente. Administração
lê métricas persistidas, não o registro local de referência.

**Limite factual:** revogação no banco é transacional; entrega do close depende da
rede. Lease do agente dura até **dois segundos**, com renovação autorizada. Não
demonstramos corte instantâneo de mídia em partição API→agente. Essa janela requer
revisão; não deve ser descrita como revogação instantânea em qualquer falha.

## FATO — fonte existente e monitor

`agent/consoleagent/spectators.py:ExistingVideoSource` lê somente `video_frame()`
do link existente, sem connect/start, nova conexão Remote Play, áudio ou comando.
Vincula link/sessão/geração. Um produtor por fonte, filas de um quadro e descarte
por leitor lento; cópia por sender evita alterar o frame do jogador.

`screen_guard.py:SpectatorScreenGate` recebe classificação em `runtime.py:_poll_screen`.
Sem tolerância para espectador: desconhecido/sistema/falha OCR corta; amostra com
mais de 1,5 s também nega. Troca de sessão/geração/link nega. Fonte revogada não
ressuscita com amostra positiva posterior. Política do jogador foi preservada.

`server.py:spectator_command` separa offer/renew/close autenticados API→agente,
sem adquirir/substituir concessão operacional do jogador. Usa `existing_rt`, nunca
cria runtime. Valida UUIDs, sessão, geração e lease. Apenas vídeo recvonly, rejeita
SCTP/application/áudio; canal/track inesperado fecha peer. Preparo/stop/revoke/
disconnect cortam antes do trabalho do runtime. Tela inválida, CPU desconhecida
ou >70%, expiração e revogação cortam track/transporte, inclusive retransmissão.

## FATO — player e fallback

`frontend/src/lib/spectator-session.ts:SpectatorSession`: vídeo recvonly, token em
memória/header, sem URL/storage. Estados idle/connecting/watching/stopped/error,
assistir/parar explícitos. Ocultar aba, sair, chegar a vez, erro ou recusa de
renovação fecham localmente e descartam SDP atrasado. Join fecha antes do preparo
e aguarda gravação pendente da preferência. Close é por tentativa individual.

`SpectatorVideo.tsx` e sala compõem `PublicStreamCard` existente: opt-out do jogador
ativo -> canal público cadastrado; sem canal -> estado vazio existente.
`public_streams_enabled` continua filtrando o canal recebido do catálogo. Sem URL
administrativa, áudio de console, controles ou compartilhamento de credencial.

## FATO — bloqueios independentes mantidos

`backend/app/services/spectators.py:REVIEW_APPROVED=False` bloqueia emissão, oferta
e renovação HTTP, independentemente da flag global ligada.
`agent/consoleagent/spectators.py:REVIEW_APPROVED=False` bloqueia rota privada e
admissão da fonte existente, independentemente da API. Rota antiga `spectator/*`
também nega. Não há env/config de bypass. Close continua permitido para limpeza.
Reconhecer título por OCR não prova ausência de overlays, perfis, chat ou terceiros.

## FATO — testes e ambiente

| Comando/validação | Resultado |
|---|---|
| `python -m unittest discover -s tests -p test_mel0133.py` | 16 passaram, 1 opcional pulado sem aiortc no Python global |
| `.venv/Scripts/python.exe -m unittest discover -s tests -p test_mel0133_database.py` | 7 passaram: PostgreSQL, concorrência, escopo, revogação, HTTP e tombstone |
| `... -m unittest discover -s tests -p test_mel0133_agent_http.py` | 2 passaram: bloqueio HTTP, zero runtime, corte antes de revoke |
| `... -m unittest discover -s tests -p test_mel0133_transport.py` | 2 passaram: oferta/renovação revogadas, rede fora da transação |
| `... -m pytest -q backend/tests/test_mel0133_spectator.py` | 1 passou: schema real, reserva paga, fila, join simulado, opt-out e sala |
| `... -m pytest -q agent/tests/test_screen_guard.py` | 45 passaram, offline/dublês |
| `node --test tests/spectator-session.test.cjs tests/spectator-fallback.test.cjs` em frontend | 7 passaram: ciclo, SDP, cancelamento, renovação e renderização do fallback |
| `npm run lint` em frontend | `tsc --noEmit` passou |
| `compileall` dos Python alterados; `git diff --check` | passaram |

PostgreSQL 18 iniciado **dentro de output desta worktree**, em `127.0.0.1:55439`,
max_connections=10, shared_buffers=16MB. Bancos `mel0133_disposable_test` (contrato
mínimo) e `mel0133_schema_test` (schema/fixture real). A cadeia completa de 99
arquivos de migrations, incluindo 099/100, aplicou em QA. Fixture de limpeza inclui
as novas tabelas. Cluster descartável encerrado ao final; nenhuma conexão com
produção, porta 8000, ConsoleAgent real ou console físico.

**WebRTC/performance:** amostra antes do teste = **59,9%** de CPU; checagem interna
seguinte encontrou **>70%** e pulou o teste. Não repetimos carga após o corte.
Não há resultado aprovado de entrega de vídeo WebRTC nesta rodada. Harness e
matriz permanecem escritos, sem execução nesta janela. Primeiro teste do schema
real corrigiu uso do fixture `reserve` (Response, não dict); fluxo final passou.

Instalações somente em `.venv`/`frontend/node_modules` da worktree, ignoradas pelo
git. Pins do produto preservados. Laboratório ajustou pyOpenSSL 25.3.0 para
compatibilidade com cryptography 46.0.7 e aiortc 1.17.0. Warnings locais de
depreciação FastAPI/Starlette não são falha de CI ou aprovação de hardware.

## HIPÓTESES e pendências

1. Integração implementada, porém entrega/cleanup de peer real pendentes de janela
   com CPU segura. Sem E2E em browser ou hardware real.
2. Produtor e filas limitadas não demonstram ausência de prejuízo ao jogador.
   Cada peer continua tendo encoder/SRTP/upload próprios; performance não aprovada.
3. OCR é periódico e não cobre todas as telas sensíveis. **Manter gates fechados**
   até revisão independente, prova adequada de privacidade e decisão jurídica.
4. Sem STUN/TURN externos ou quota TURN de espectador; modo atual é direto, sem
   infraestrutura/gasto novo. WAN/NAT restrito pode falhar com segurança.
5. Revisar lock order com caminhos existentes e stress entre consoles/usuários;
   PG aborta deadlocks, mas stress cruzado não foi executado. Retenção de metadados/
   outbox e métricas de NVENC/upload dependem de decisão operacional.
6. Matriz 1/0,1/1,1/3,1/5,2/0,2/6,2/10 com PS5 real fica para owner. Aceites
   +5 ms p95 comandos e +10 ms p95 vídeo não foram medidos/aprovados.

## Commits e handoff

`ab0afc7`: autoridade/banco/transporte; `4678002`: fonte e monitor;
`e24e3b3`: tentativa/tombstone; `36483bd`: player/fallback;
`93b5fed`: gates HTTP/corte antes do preparo; `4b63128`: negociação e métricas.
Commit final inclui teste de schema real, fixture e relatório; hash no retorno.
Entrega para **revisão independente com mídia privada bloqueada**. Sem PR, deploy,
restart de serviço existente, aplicação em produção, Trello ou aprovação própria.
