# MEL-0133 — implementação e evidências por rodada

## Correção do CI do PR 393 (12/12/2026)

Tarefa `task_c7580e1926c8`, despacho `ctx_a8167242768d`, base `c42bbb9`.
Logs lidos dos jobs `150722685771` e `150722685743`; ambas as falhas foram
reproduzidas localmente antes da alteração.

- `waiting_room`: reserva parcial sem `mode` ou coluna de preferência agora
  deixa a funcionalidade opcional de espectador desligada, sem leitura extra de
  settings/autoridade. Ausência de metadados **não concede** transmissão. O
  comportamento de pausa/preparo e as asserções de BUG-0069 foram preservados;
  novos asserts confirmam configured/broadcast_allowed/enabled False.
- `test_migration_preserves_existing_overlaps`: a falha era do fixture que volta
  às dependências de 061, não do caminho forward de migrations. Ele já removia
  objetos aditivos 070/084/092, mas mantinha `spectator_console_changed` de 100
  dependente da coluna a remover, e o FK dos grants para a identidade física.
  O fixture agora retira o módulo aditivo de espectador **apenas dentro da
  transação force_rollback do teste**, reexecuta 062 e mantém as verificações de
  reservas/sobreposições. Novos asserts após rollback provam que tabela e trigger
  modernos foram restaurados. Não foi removida restrição de produção, alterada
  migration antiga ou contornado checksum/migrator.

Verde local, PostgreSQL descartável exclusivo `127.0.0.1:55439`:

```
pytest -q backend/unit_tests/test_bug0069.py                              # 8 passaram
pytest -q backend/tests/test_physical_console.py backend/tests/test_mel0133_spectator.py
                                                                       # 18 passaram
```

Gates autorizados True preservados. Nenhuma migration ou alteração em produção;
nenhuma etiqueta/aprovação aplicada. O push na branch do PR dispara nova CI;
resultado/link do run final consta no retorno do worker e em `gh pr checks 393`.

---

## R3 — correções antes da liberação autorizada pelo owner (12/12/2026)

Tarefa `task_f921c992bad6`, despacho `ctx_0735e3f47c95`, base `c9c00d7`.
Owner autorizou gates ligados e migrations 099–102; **o executor não aplica em
produção nem abre PR**. Os blocos antigos abaixo são históricos. Nesta rodada
as correções são commitadas com gates False, seguidas de último commit pequeno
somente com gates True e contrato de teste ajustado; hashes no retorno do worker.
Autorização de liberação não equivale a prova de OCR/PS5 real ou parecer jurídico.

### Correções (FATO de código e QA)

- **M1:** contrato API→agente usa `lease_ms` inteiro entre 1 e 2000, nunca
  timestamp de parede. `PeerLease` mede com relógio monotônico local. Negociação
  tem teto duro de 10 s, **sem envio de vídeo/RTP antes do primeiro renew**;
  renew só é aceito após answer pronto. Depois disso cada autorização dura
  no máximo 2 s, sem ressurreição de lease expirado. Track/transporte aguardam
  autorização inicial e continuam cortando por sessão, tela, CPU e expiração.
  Testes simulam skew de parede ±10^12 s, handshake de 5 s, teto de 10 s,
  expiração e durações inválidas. HTTP também prova contrato relativo com skew.
- **M3b:** `set local lock_timeout='3s'` prefixa 099, 100, 101 e 102. O migrator
  já envolve cada arquivo em transação. Teste segura lock em reservations e
  comprova LockNotAvailable em vez de espera indefinida (statement_timeout
  secundário de 5 s só no teste).
- **B1:** 100 revoga explicitamente anon/authenticated nas três tabelas, cada
  papel condicionado à própria existência. QA simula default privileges do
  Supabase e verifica SELECT/INSERT/UPDATE/DELETE efetivamente revogados.
- **B2:** 102 trata DELETE usando OLD.key e revoga quando a chave some; string
  JSON "true", null e qualquer valor diferente do booleano true também revogam.
- **B5:** gate fechado evita eligible na sala e evita classificação/OCR/observações
  extras de espectador no monitor; testes falham se esses caminhos forem chamados.
- **B7:** cap `spectator_max_per_console` entra em CRITICAL_SETTINGS; teste confirma
  admin 403 e superadmin 200 também para o limite.
- **B8:** novo job obrigatório `spectator-database` em ci.yml provisiona PostgreSQL
  16 próprio na porta 55439, DSN `mel0133_ci_test`, e roda a suíte unittest de banco
  com MEL0133_TEST_DSN. Agregador CI e resumo dependem dele. gate.yml intocado.
- **B6:** descrição de PR preparada em `output/mel0133_pr_body.md`, com rollback
  funcional preferido e SQL estrutural manual, sem executar rollback nem abrir PR.
- **M2:** detector inclui troféu/trophy, convite/invitation, amigo online, gravação/
  recording, captura/screenshot, download/atualização/update, bateria/battery e
  ID PSN/online ID. Fixtures PT/EN sintéticas cobrem as novas assinaturas. Continuam
  existindo falsos negativos e possíveis falsos positivos; não é reconhecimento
  universal de nomes/IDs ou de qualquer banner.
- Aviso não afirma mais “permanece bloqueado”: explica fallback sem proteção válida,
  preservando limites de detecção, retenção pendente e opção de retirada durante jogo.

### Evidência e limites

Antes do flip: suíte leve de agente/núcleo/transporte/HTTP passou (106 testes;
teste HTTP adicional de skew também passou), banco passou com novos casos de
permissões/DELETE/valores inválidos e schema real passou com quatro casos. Testes
finais exatos após flip constam no handoff; resultados repetidos não são somados.
`node --test` de sessão/fallback: 10 passaram; `tsc --noEmit` passou.

**Loopback real sintético passou nesta rodada:** CPU amostrada em 1,4%, apenas
127.0.0.1, duas conexões de espectador com fonte gerada, entrega de frame, revogação
e isolamento de peer; 1 teste passou em 1,99 s. Não é PS5, hardware, WAN, OCR WinRT
ou benchmark de impacto no jogador. Matriz/performance e prova D2 continuam pendentes.

Migrations modificadas só foram aplicadas em bancos QA descartáveis exclusivos
da worktree (`127.0.0.1:55439`). **Checksums 099–102 mudaram por instrução do owner**:
se outro ambiente já aplicou versões anteriores, o migrator vai recusar divergência.
Não editar checksums nem contornar proteção: coordenador precisa plano forward ou
reconciliação autorizado. O rascunho de PR destaca isso e o rollback.

CI foi configurado e validado localmente como YAML, mas não foi executado em GitHub
nesta branch (sem PR). Nenhum resultado de CI remoto foi inventado. Nenhuma migration
em produção, restart de serviço existente, sessão de cliente ou console real foi usado.

---

## Atualização: decisões D1–D5 e fonte exclusiva PS5 (12/12/2026)

Tarefa `task_a0c938739e40`, despacho `ctx_4abb0a1fe0e0`, base `01a9e7e`.
Incorpora os esclarecimentos `msg_097f9922775f`, `msg_da379aeebc4f` e
`msg_cb87321376f9` do coordenador/owner. Ambos `REVIEW_APPROVED` permanecem False.

**FATO — D4:** componente `SpectatorPreference.tsx` compartilhado entre a sala
`sessoes/[id]` e o jogador ativo em `jogar/[sessionId]`. A preferência continua
exclusiva do dono e pode ser desmarcada durante a partida. O estado da sessão
expõe a conjunção das preferências da reserva/sessão. Teste no schema real verifica
True→False via API durante sessão ativa, concessão revogada, jogador permanecendo
ativo e tentativa de alteração por outro usuário negada. Trigger/outbox/lease
existentes fazem o corte; isso não prova “zero milissegundo” em falha de rede.

**FATO — D5:** `spectator_mode_enabled` e `spectator_console_ids` entram em
`CRITICAL_SETTINGS`: somente superadmin pode alterá-los, incluindo ligar e mudar
allowlist. Admin comum recebe 403; superadmin recebeu 200 no QA, com auditoria.

**FATO — D1/D3:** o aviso/consentimento compartilhado informa vídeo do PS5 para
pessoas da fila, retirada a qualquer momento inclusive durante o jogo, fallback
no canal cadastrado (ou estado vazio), registro/retenção de identificadores/datas/
resultados de tentativas e ausência de gravação do vídeo. Explica que telas
sensíveis não são conteúdo autorizado, o guard precisa estar ligado e pode falhar
ou demorar. Prazo de retenção e avaliação LGPD/PlayStation seguem pendentes antes
da liberação: não foi inventado prazo nem prometida garantia. Texto é aviso da UI,
não uma nova versão publicada dos termos jurídicos. Default true foi preservado;
nenhuma ação retroativa ou aplicação em produção foi feita.

### Fonte e captura: confirmado no código

`DirectLink.raw_remote_play_video=True` identifica frames do receiver Remote Play;
`PsnLink` herda esse caminho. `ExistingVideoSource.allowed` exige essa capacidade,
target PS5, mesmo link/sessão/geração, guard e dois gates de tela válidos. Lê apenas
`link.video_frame()`. O legado `ChiakiLink.video_frame()` pode capturar janela/tela
do host e **não é admitido para espectadores**. Não há getDisplayMedia,
getUserMedia, câmera ou captura do navegador do jogador no fluxo espectador.
Testes recusam fonte de janela antes de ler frame; o harness do browser falha se
qualquer captura de tela/câmera/microfone for solicitada.

### Guard obrigatório e detecção de overlays

`spectator_authority.eligible` exige `screen_guard_enabled=True`, inclusive para
renovação. Migration **102_spectator_screen_guard.sql**, aplicada só em QA,
revoga concessões/outbox ao desligar o guard global. Guard local desligado também
nega `ExistingVideoSource`; sem proteção a sala usa a transmissão cadastrada.

O screen_guard existente já reconhece assinaturas de conectar controle, uso por
outro usuário, seleção/lista de perfis, boas-vindas/fechar aplicativo, “Menu
inicial/Menu do PS4/Menu do PS5”, menu rápido/energia e heurísticas de home PS4.
Não significa que todo menu PS5 ou todo overlay seja identificado. O corte por
sessão/geração/perfil do F3 é herdado por `media_allowed` e pelos gates de envio.

Novas heurísticas **somente para o espectador**, sem mudar a política do jogador:
OCR no quadro do console, com regiões normalizadas típicas PS5:

- banner superior direito: `(0.50,0.00,1.00,0.30)`;
- chat lateral direito: `(0.50,0.20,1.00,0.95)`;
- chat lateral esquerdo: `(0.00,0.20,0.50,0.95)`.

Assinaturas PT/EN incluem notificação, nova mensagem/mensagem recebida, botão PS,
bate-papo/chat/party, grupo de voz/entrada no grupo, enviar mensagem, centro de
controle e alternar usuário. Full-frame OCR também é verificado. Missing pixels,
erro/tipo inválido de OCR e amostra vencida negam. Epoch impede que uma fonte
antiga ressuscite após o overlay sumir. Regiões são lidas apenas quando uma fonte
PS5 solicita monitoramento; imagens e textos não são gravados. Primeira conexão
pode precisar aguardar/repetir após a primeira amostra de regiões: inicialmente
o gate extra é fechado. Custo e falsos positivos/negativos não medidos em hardware.

Fixtures em `agent/tests/fixtures/spectator_ps5_overlays.json` usam imagens/textos
sintéticos de mensagem, notificação EN, chat nas duas laterais, central de controle,
HUD e banner vazio. Teste integrado do monitor mostra fonte cortada por mensagem,
sem interromper a política do jogador e sem reativar a fonte velha.

### Tempo de corte: alvo da prova D2, não garantia ponta a ponta

- Depois de **classificar** como não confiável, `allowed()` nega o próximo frame/
  RTP/retransmissão; watcher tenta fechar o peer a cada 50 ms, sujeito ao scheduler.
- Se API/revogação não alcançar o agente, lease local é de até **2 s** desde a
  última autorização; gate de envio expira mesmo antes do cleanup do peer.
- Monitor é periódico (`MONITOR_INTERVAL=1 s`) e amostras expiram em 1,5 s;
  tempo de OCR/scheduler e falsos negativos impedem afirmar máximo universal
  de dois segundos desde o **aparecimento** da tela/overlay.
- No navegador, watchdog de 1,8 s sem renovação bem-sucedida fecha mídia e aciona
  fallback sem esperar indefinidamente por HTTP/ICE. Timer e buffers do navegador
  também precisam medição real; fallback de erro usa `PublicStreamCard`.

Na bancada, medir separadamente aparição→veredicto, veredicto→último RTP/frame
apresentado e último lease→corte/fallback, incluindo perda da API, troca de perfil,
menu sobre jogo, notificação/chat nas regiões e variantes fora delas. Teste finito
não certifica ausência universal de dados sensíveis. Gates ficam fechados.

### Testes desta rodada (FATO)

- Agente: overlays (10), screen_guard existente (45) e núcleo MEL-0133 sem
  `real_webrtc` (16): **71 passaram**, um teste WebRTC desmarcado explicitamente.
- Banco/HTTP isolado: **11 passaram**, incluindo guard off/revogação e migration 102.
- Schema/API completo: **3 passaram**, incluindo opt-out ativo e papéis admin/superadmin.
- Transporte/backend: **6 passaram**; HTTP agente: **2 passaram**.
- Frontend: **10 passaram** (consentimento, fonte, fallback, SDP, cancelamento e
  watchdog de renovação); `tsc --noEmit` passou.
- Total distinto: **103 testes passaram**, sem mídia/hardware real. `compileall`
  e `git diff --check` passaram. Novo detector inicialmente falhou por ausência
  da função; fixtures depois passaram. Testes usam OCR injetado, não OCR WinRT real.

QA exclusivo reutilizado em `127.0.0.1:55439`, bancos descartáveis da worktree;
102 aplicada apenas ali, inclusive pela cadeia real. Cluster encerrado ao final.
Sem PR, deploy, restart de serviços existentes ou migration em produção.
Pendentes: prova D2/PS5 e performance, privacidade fora das heurísticas, revisão
independente, retenção e jurídico. Nenhuma decisão do owner abre os gates nesta entrega.

---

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
