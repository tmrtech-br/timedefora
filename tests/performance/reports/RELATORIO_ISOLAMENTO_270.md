# Card #270 — isolamento e contenção entre cinco sessões PS5

## Conclusão e alcance

Recomendação: manter a arquitetura atual até existir comparação medida em janela
autorizada. Há domínios compartilhados capazes de causar interferência, mas não
há evidência neste trabalho de que processos por console reduziriam a cauda de
latência com consumo aceitável. Nenhum código de produto foi alterado.

Entregue: inspeção estática, harness offline de injeção em cinco sessões mock e
testes deterministas. **Pendente: comprovar ausência de cascata, redução da cauda
e consumo real em cinco sessões de QA/PS5.** Não declarar o aceite físico cumprido.
O impedimento informado no despacho é ConsoleAgent de produção ativo (PID 16064);
não foi executado preflight nem carga real para reconfirmá-lo, nem houve contato
com esse processo. Não executar carga enquanto a guarda do laboratório bloquear.

Base da leitura: `fd87384ac5fd5c413c2214bd4e12c8f631379102`, com #264/#273/#274; o código em
revisão de #268/#269 não está incluído nas conclusões de comportamento. Reavaliar
após integração, sem sobrepor `resource_budget.py`, `video_encoder.py` ou `webrtc.py`.

## Fatos no código e hipóteses a medir

| Domínio | Fato verificável nesta revisão | Hipótese / limite da conclusão |
|---|---|---|
| Loop WebRTC | `agent/consoleagent/server.py:86` cria um hub por aplicação; `_webrtc` em `server.py:291,325` aguarda `hub.answer`. `webrtc.py:207,210,371` usa o executor padrão do loop corrente. | Dentro de uma instância/worker ASGI, callbacks WebRTC disputam o loop e o executor padrão. Bloqueio síncrono nesse loop pode atrasar as outras sessões. Não foi medida a duração desses bloqueios nem inferida a quantidade de workers da implantação. |
| Loop Remote Play | `DirectLink._ensure_loop`, `agent/consoleagent/links.py:353-361`, cria loop/thread por instância; `_run` espera `Future.result(timeout)`. | Não existe um único loop para todo o processamento Remote Play. Esperas síncronas prejudicam o chamador se este for o loop compartilhado; não atribuir todas as chamadas `_run` ao loop da API sem rastrear cada rota. |
| Jobs / concorrência | `ConsoleRuntime`, `runtime.py:241,243,769,778`, tem locks e thread de job, incluindo espera pelo job anterior. `WebRtcHub.answer`, `webrtc.py:543,553`, serializa negociação por console. | A trava de negociação é por console, não global. Jobs, threads e callbacks ainda disputam CPU/memória do processo e do host. Não há medição de lock contention neste card. |
| Executores | `pyremoteplay/session.py:316` cria `ThreadPoolExecutor` por sessão; `_run_io`, `session.py:587-595`, submete a ele. O worker AV é agendado em `session.py:581`. Captura WebRTC usa `run_in_executor(None, ...)`, `webrtc.py:207-210`. | Executor Remote Play não equivale ao executor padrão WebRTC. Saturação deste último pode atrasar capturas e áudio global; um executor por sessão também pode multiplicar threads. Não supor número real de workers ou saturação. |
| I/O síncrono | `_AudioClock.wait` é cooperativo (`webrtc.py:307-317`); captura/conversão `_grab` é delegada ao executor (`webrtc.py:163-210`). `AVHandler.process_packet` faz `time.sleep(0.0001)` em fila vazia (`pyremoteplay/av.py:124-139`), no worker AV. | Não classificar qualquer `time.sleep` como bloqueio do loop da API. Logging síncrono, escrita em disco e callbacks precisam de perfil por thread. O writer de diagnóstico é dedicado (`perf_diagnostics.py:310,567,581`). |
| Filas / pressão | `AVHandler` mantém `deque(maxlen=5000)` e, no overflow, limpa e para sua sessão (`pyremoteplay/av.py:59,104-116`). `FrameReceiver` guarda último vídeo e áudio com deque/lock por instância (`links.py:1160-1175,1222-1234,1266-1326`). | Overflow tem ação local no código, mas não prova ausência de efeito em CPU, executor ou GPU das outras sessões. Tempo na fila e perda devem ser correlacionados por sessão. |
| Cópias / memória | `_grab` reutiliza `av.VideoFrame` quando possível; resize/reformat e conversão de ndarray continuam possíveis (`webrtc.py:181-198`). Áudio faz `to_ndarray`, `astype`, `concatenate` e novo `AudioFrame` (`links.py:1369-1388`). | Alocação/cópias podem pressionar memória/cache/GC. Não assumir zero-copy ponta a ponta, nem custo dominante sem perfil. Não transportar frames crus por IPC como solução presumidamente barata. |
| GIL / threads | Sessões, threads, executores e objetos Python coexistem no processo. Decodificação passa por PyAV (`pyremoteplay/receiver/__init__.py:249-262`). | Em CPython com GIL habilitado, trechos Python competem pelo GIL; não foi medido tempo de retenção/liberação por PyAV/FFmpeg/NumPy nem perfil do binário de produção. CPU alta não prova contenção de GIL. |
| GC / fechamento | #274 documenta retenção de sender até GC e recuperação após coleta em `RELATORIO_ESTABILIDADE_5_SESSOES.md`, seção 3.1; o fechamento tem tasks por peer (`webrtc.py:818,842,850,885`). | Retenção transitória não prova vazamento NVENC. Pausas de GC correlacionadas a loop lag são hipótese; não habilitar `gc.collect()` periódico nem alterar thresholds sem evidência. |
| GPU / falha | `video_encoder.py:117-138` cria contexto por encoder; `_encode_frame`, linhas 141-151, faz fallback de hardware para software por instância. | Contexto por sessão não reserva GPU/NVENC/VRAM exclusivos. Fallback simultâneo pode pressionar CPU. Processos separados continuam no mesmo dispositivo; driver/GPU/host permanecem pontos compartilhados. #269 está em revisão e pode mudar este caminho. |
| Observabilidade existente | `perf_diagnostics.py:321-357` mede loop lag, profundidade do executor e espera de probe; `:471-507` coleta CPU por processo/thread. | Reutilizar #264 e orçamento #268 após integração. CPU por thread não cobre toda CPU de workers nativos, e não quantifica GIL; métricas por sessão no mesmo loop podem observar o mesmo atraso. |

Arquivos adicionais necessários à leitura: `server.py`, `links.py`, `runtime.py`,
`perf_diagnostics.py`, `pyremoteplay/session.py`, `av.py`, `stream.py` e
`receiver/__init__.py`. Nenhum foi modificado. Os achados já encaminhados como
#290 (áudio global), #291 (retry de fechamento), #292 (ciclo de referência) e
#293 (loop/timers) permanecem fora do escopo. Em particular, não se pode declarar
isolamento de privacidade do produto com o fallback global ainda pendente.

## Harness offline integrado ao laboratório #273

Arquivo: `tests/performance/streaming_lab/session_isolation.py`.
`Injection` valida modo, alvo e limites; `run_scenario` executa agenda discreta
com cinco `MockSession`, relógio virtual e um frame em voo por sessão;
`compare_scenarios` compara baseline idêntica com a execução injetada.
Reutiliza `streaming_lab.metrics_eval.summarize_distribution` e `detect_freezes`,
incluindo silêncio inicial/final/total. Janela máxima de 10 s virtuais, período
mínimo de 1 ms e executor modelado limitado a 32 workers. Sem sockets, threads,
subprocessos, encoders, sleeps reais ou dependências novas.

Injeções únicas no primeiro frame do alvo após o instante configurado:

- `slow`: espera cooperativa local de 600 ms.
- `failure`: perda de um frame e erro local registrado; a recuperação local é
  uma **premissa do mock**, não teste do tratamento de exceções do produto.
- `reconnect`: indisponibilidade local de 600 ms, nova geração no retorno;
  não reaproveita frame pendente da geração anterior.
- `loop_block`: controle adversarial que ocupa o loop comum por 600 ms.
- `executor_slow`: ocupa um worker compartilhado por mais 600 ms.

Baseline: janela de 2000 ms, período de 20 ms (50 Hz **do modelo**, não os 60 FPS
do aceite), serviço de 1 ms, cinco workers. Quatro vizinhas são comparadas
individualmente por frames/perdas, erros, geração, p99, maior atraso de dispatch,
espera no executor e freezes. O relógio descarta slots perdidos sem rajada de
frames de compensação. Evento fora da janela ou que não foi disparado falha
explicitamente, evitando falsa aprovação por injeção não aplicada.

| Cenário com alvo 0 | Quatro vizinhas | Delta p99 por vizinha | Freeze por vizinha | Maior lag / espera |
|---|---|---|---|---|
| Lentidão cooperativa | Idênticas à baseline | 0 ms | 0 | 0 / 0 ms |
| Falha local | Idênticas à baseline | 0 ms | 0 | 0 / 0 ms |
| Reconexão | Idênticas à baseline | 0 ms | 0 | 0 / 0 ms |
| Bloqueio do loop | Impacto detectado em todas | +186 ms | 1 | 600 / 0 ms |
| Executor lento, 5 workers | Idênticas à baseline | 0 ms | 0 | 0 / 0 ms |
| Executor lento, 1 worker | Impacto detectado em todas | +186 ms | 1 | 0 / 601–604 ms |

Todos os números acima são **simulação de tempo virtual**, não medição de FPS,
controle, encode, GIL, RAM ou GPU reais. O contraste entre capacidades do executor
testa a sensibilidade do detector; não recomenda alterar seu tamanho no produto.
`hardware_validated=false`, `resource_measurements=null`. O p99 da janela completa
pode diluir incidentes curtos; por isso perda, max e freeze são avaliados também.
O harness não executa código de isolamento do ConsoleAgent e não comprova
ausência de cascata no produto nem ganho de uma intervenção arquitetural.

Comandos na raiz desta worktree (Python 3.14 disponível com pytest 9.0.3):

```powershell
py -3.14 -m pytest tests/performance/test_session_isolation.py -q
$env:PYTHONPATH = (Resolve-Path tests/performance).Path
py -3.14 -m streaming_lab.session_isolation --suite
py -3.14 -m streaming_lab.session_isolation --kind executor_slow --executor-workers 1
```

Evidência reproduzível: `session_isolation_offline.json`, gerado com `--suite`.
Testes: 37 aprovados, incluindo todos os cinco alvos para slow/failure/reconnect,
detecção de cascata sem exceções, saturação, repetibilidade, indisponibilidade
total e validação fail-closed. Recursos reais são bloqueados por monkeypatch em
teste dedicado. Antes da implementação, a coleta falhou por módulo inexistente
no Python 3.14. Python 3.11/3.13 padrão não tinham pytest; nada foi instalado.
Essa execução valida o harness; não reproduz um defeito novo de produto.

## Arquitetura atual versus processos por console (somente desenho)

| Aspecto | Atual: processo com loops/threads por link | Processo por console |
|---|---|---|
| Latência / GIL | Loop API/executor compartilhados; parte do trabalho AV já dedicada | Isola loop e, em CPython com GIL, intérprete por worker; adiciona IPC e agendamento do SO |
| IPC / propriedade | Referências locais a receiver/frames | Envelope com console, sessão, geração, prazo e sequência; filas limitadas; descartar mensagem antiga; definir dono e revogação do recurso |
| Memória / cópias | Bibliotecas/contextos e frames no mesmo espaço | Baseline por processo e contextos extras; serializar frame cru é caro; shared memory exige ownership, vida útil e limpeza após crash; comparar com transporte de H.264 comprimido antes de escolher |
| GPU | Contextos diferentes disputam GPU/NVENC/VRAM | Mesma disputa, potencialmente mais contextos; orçamento global #268 deve continuar com autoridade única |
| Falhas | Exceção local pode ser tratada; crash/OOM de processo afeta todos | Contém crash do worker; OOM do host e falha de driver/GPU continuam comuns |
| Supervisão | Runtime/leases e fechamento atuais | Supervisor, heartbeat, backoff limitado, restart budget, drenagem, revalidação de lease e prevenção de dois donos do console; nunca restart automático do console físico |
| Custo operacional | Menor mudança, diagnóstico #264 disponível | Mais lifecycle, handles, logs, cenários de IPC quebrado e limpeza; teste de privacidade também obrigatório |

Não implementar worker/processo, IPC ou mudança de executor agora. Só considerar
protótipo em card separado se o perfil demonstrar contenção compartilhada
persistente após #268/#269 e correções específicas já abertas, com ganho de p95/p99
e consumo medidos em condições equivalentes.

## Medição pendente: janela e hardware autorizados

1. Coordenador/owner define janela dedicada e disponibiliza cinco PS5 de QA.
   Preflight existente #273 deve aprovar host livre, opt-in, limites e destinos;
   não contornar a guarda nem interromper o ConsoleAgent de produção.
2. Após integrar #268/#269, registrar hash, Python/GIL, flags, versão de codec,
   resolução, 60 FPS, bitrate, orçamento e GPU. Baseline #263 comparável; capturar
   período estável antes/durante/depois e repetir cada alvo 0..4, uma injeção por vez.
3. Adaptar as mesmas intenções de injeção em sessões **somente de QA**: atraso de
   origem, exceção no adapter e reconexão autorizada. Não expor endpoint de falha
   no produto. A camada offline entregue não faz essa conexão automaticamente.
4. Reutilizar telemetria #264/#273: loop lag e executor wait/queue; fila AV/idade,
   drops, cópias/allocs, CPU por thread/processo e nativa, threads/handles, RSS,
   GC (callbacks temporários em QA), GPU/VRAM/NVENC e saúde de cada sessão. Para
   atribuir GIL, perfil compatível com a versão do intérprete em QA; CPU apenas
   não basta. Guardar dados anonimizados.
5. Comparar quatro vizinhas com sua própria baseline: freezes estritamente
   >500 ms = 0, controle p95 <5 ms, encode NVENC p95 <12 ms a 60 FPS e perda <0,5%.
   Relatar p99/max e janelas do incidente, erros/reconexões, orçamento agregado e
   recuperação de recursos. `null` ou ausência de amostra nunca aprova uma meta.
6. Para justificar qualquer mudança, definir antes do ensaio o orçamento de
   consumo com #268/owner; comparar deltas e repetibilidade, sem inventar limite
   de "desproporcional" após ver resultados. Estabilidade longa permanece #274;
   regressivo centralizado só na etapa final quando solicitado.

Risco residual: isolamento de processamento não resolve automaticamente áudio
global, retry de fechamento, retenção de sender ou loop/timers (#290–#293).
Sem janela/hardware, as metas reais e a aprovação humana de área sensível
continuam pendentes. CI não foi disparado por este executor; sem push/PR/deploy.
