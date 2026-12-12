# Relatório de Estabilidade Prolongada e Recuperação de Recursos — 5 Sessões PS5 (Card #274)

**Gerado em (UTC):** 2026-12-12T01:35:21Z  
**Host de QA:** Windows-11-10.0.26300-SP0 | Python 3.13.5 | CPU 8 núcleos lógicos | RAM 16215.1 MiB  
**GPU / NVENC no momento da coleta:** {"gpu_util_pct": 0.0, "vram_util_pct": 0.0, "vram_used_mib": 0.0, "vram_total_mib": 4096.0, "nvenc_sessions": 0, "nvenc_avg_fps": 0.0, "nvenc_avg_latency_us": 0.0}  
**JSON correspondente:** [agent_stability_5sessions.json](agent_stability_5sessions.json)  
**Validação metodológica (`report_violations`):** `[]`

> **Aviso obrigatório:** Validação automatizada de QA isolado (offline/unitário e, quando o host estiver livre, loopback local aiortc sem STUN externo). NÃO substitui nem aprova bancada física de 5 consoles PS5 reais nem janelas prolongadas de 30min, 2h e 4h, que permanecem BLOQUEADAS até autorização e hardware.

---

## 1. Status Geral das Etapas (QA Automatizado vs Etapas Bloqueadas)

| Etapa / Cenário | Ambiente | Status | Evidência / Motivo |
|---|---|---|---|
| Rotação 5 sessões (3 ciclos + 3 reconexões) | QA isolado (`iceServers=[]`, CPU `libx264`, 0 GPU) | **PASSOU (3 ciclos sinteticos em loopback, sem PS5 fisico)** | Pós-GC: peers=0, `_closing`=0, tasks Δ=0, threads Python Δ=0, buffers=0, encoders=0, RSS Δ=+7.44 MB |
| Falha de fechamento (`close` travado / timeout) | QA isolado (offline em `WebRtcHub`/`DirectLink`/`PsnLink`) | **PASSOU** | Retenção de referências validada em `_closing`/`peers`/`device`/`_connection`; defeito real reproduzido em `agent/consoleagent/webrtc.py:839-858` |
| Isolamento de privacidade e áudio (5 sessões) | QA isolado (`FrameReceiver` + `ReceiverAudioTrack` + guards) | **PASSOU** | 0 cross-talk em 5 frequências ortogonais; revogação imediata; 0 vazamento pós-rotação; risco real de fallback documentado em `webrtc.py:755-764` |
| Loopback controlado (guarda de host `assert_host_ready_for_benchmark`) | Host local (`PERF_QA_OPT_IN=1`) | **BLOCKED** | [BLOQUEADO POR SEGURANÇA] Processo ativo de console/ConsoleAgent detectado no host (pid=<anonimizado>, name='python.exe'). Aborte para proteger jogadores. |
| Janela `30min` (5 sessões) | Gate `PERF_QA_OPT_IN=1 + PERF_STABILITY_LONG_AUTH=30m (ou 1) + host livre sem ConsoleAgent` | **BLOQUEADO / PENDENTE DE HARDWARE E JANELA AUTORIZADA** | Janela contínua de 30 minutos com 5 sessões reais/dedicadas não autorizada neste ciclo e bloqueada enquanto o guarda fail-closed detectar processo compatível com ConsoleAgent no host (inferência por nome/cmdline). |
| Janela `2h` (5 sessões) | Gate `PERF_QA_OPT_IN=1 + PERF_STABILITY_LONG_AUTH=2h (ou 1) + host livre sem ConsoleAgent` | **BLOQUEADO / PENDENTE DE HARDWARE E JANELA AUTORIZADA** | Janela prolongada de 2 horas para detecção de drift lento de RAM/VRAM/handles/FDs pendente de janela dedicada autorizada pelo owner. |
| Janela `4h` (5 sessões) | Gate `PERF_QA_OPT_IN=1 + PERF_STABILITY_LONG_AUTH=4h (ou 1) + host livre sem ConsoleAgent` | **BLOQUEADO / PENDENTE DE HARDWARE E JANELA AUTORIZADA** | Janela de resistência estendida de 4 horas pendente de janela dedicada e autorização do owner. |
| Janela `bancada_fisica_5_ps5` (5 sessões) | Gate `PERF_QA_OPT_IN=1 + PERF_STABILITY_LONG_AUTH=1 + PERF_STABILITY_PHYSICAL_BENCH_AUTH=1 + 5 consoles PS5 físicos em bancada autorizada pelo owner` | **BLOQUEADO / PENDENTE DE HARDWARE E JANELA AUTORIZADA** | Proibido usar rede de clientes ou hardware físico sem autorização expressa; testes offline/loopback nunca substituem nem aprovam validação física de 5 PS5. |

---

## 2. Achados da Inspeção Somente Leitura em `agent/consoleagent/`

> **Escopo preservado:** Nenhum arquivo de produto em `agent/consoleagent/` foi alterado neste card. Os defeitos reais abaixo foram confirmados por leitura de código e reprodução automatizada em `tests/performance/` para encaminhamento do coordenador ao **Codex**.

### STAB-274-01 — [ALTO] Fallback silencioso para LoopbackAudioTrack (saída global do PC) quando link.audio_track() retorna None
- **Referências:** `agent/consoleagent/webrtc.py:755-764`, `agent/consoleagent/webrtc.py:320-386`, `agent/consoleagent/links.py:142-143`, `agent/consoleagent/links.py:730-731`
- **Relacionado:** AUD-023, 5-sessoes-ps5
- **Evidência:** Em webrtc.py:756 (`a = link.audio_track() or make_audio_track()`), se `link` for `ChiakiLink` (links.py:142-143 sempre retorna None) ou `DirectLink`/`PsnLink` momentaneamente sem `self.receiver` (links.py:730-731), o agente abre `sc.default_speaker()` com `include_loopback=True` (webrtc.py:348-350), capturando TODO o áudio do Windows e violando isolamento entre 5 jogadores. Além disso, `LoopbackAudioTrack` cria thread daemon `audio-loopback` sem referência/join (webrtc.py:341), chama `CoInitializeEx` sem `CoUninitialize` (webrtc.py:347) e não verifica `readyState != 'live'` em `recv()`.
- **Ação recomendada (Codex):** Encaminhar ao Codex: proibir fallback para `make_audio_track()` em modo multi-console/DirectLink/PsnLink (falhar fechado sem áudio ou exigir trilha dedicada por console), adicionar `CoUninitialize()` em `finally`, armazenar/fazer join da thread e checar `readyState != 'live'` em `LoopbackAudioTrack.recv()` e `ReceiverAudioTrack.recv()` (links.py:1353-1382).

### STAB-274-02 — [ALTO] Task falha de transport_disposal (e control_stop_task) fica em cache permanente impedindo retry em confirm_closed()
- **Referências:** `agent/consoleagent/webrtc.py:836-862`, `agent/consoleagent/webrtc.py:885-912`, `agent/consoleagent/webrtc.py:815-822`
- **Relacionado:** BUG-0088, BUG-0107
- **Evidência:** Em `WebRtcHub._close_peer()` (webrtc.py:839-858), quando `pc.close()` estoura o timeout de 5s, `entry['transport_disposal'] = asyncio.create_task(dispose())` é salvo. Se `dispose()` falhar (ex.: erro transitório em `transport.stop()` ou ausência de transportes), `entry` é preservado em `self._closing[console_id]` (webrtc.py:888-895), mas no retry de `confirm_closed()` (webrtc.py:911) a linha 840 checa apenas `if disposal is None:` (sem `or disposal.done()`). O retry apenas reaguarda a Task já falha e relança a mesma exceção para sempre, mesmo que o transporte se recupere ou `peer_close_task` conclua. O mesmo padrão existe em `control_stop_task` (webrtc.py:815-822). Além disso, se `dispose()` sucede enquanto `peer_close_task` continua preso, `entry` é removido de `_closing` (webrtc.py:891-895) deixando `peer_close_task` pendente em background segurando referência forte a `pc`.
- **Ação recomendada (Codex):** Encaminhar ao Codex: recriar `transport_disposal` (e `control_stop_task`) quando `task.done()` com exceção ou verificar primeiro se `peer_task.done()` concluiu com sucesso; rastrear `peer_close_task` pendentes em métrica dedicada até a conclusão.

### STAB-274-03 — [BAIXO/MEDIO] Ciclo de referência forte em observe_sender/observe_network retém RTCRtpSender até GC cíclico (NVENC não evidenciado)
- **Referências:** `agent/consoleagent/media_telemetry.py:182`, `agent/consoleagent/media_telemetry.py:412`, `agent/consoleagent/webrtc.py:416`, `agent/consoleagent/webrtc.py:456-457`, `agent/consoleagent/webrtc.py:804-897`
- **Relacionado:** AUD-023, Card #264
- **Evidência:** `observe_sender` (media_telemetry.py:412) e `observe_network` (media_telemetry.py:182) atribuem closures que capturam `sender` diretamente em `sender._next_encoded_frame` e `sender._handle_rtcp_packet` (idem `attach_fps_adapter` em webrtc.py:416 e `connect_passthrough_feedback` em webrtc.py:456-457), criando ciclo `sender <-> closure` coletado apenas pelo GC geracional (`senders_retained_before_gc_cumulative=18`, `senders_alive_after_final_gc=0`). Ressalva metodológica: no `aiortc 1.17.0`, `RTCRtpSender` limpa `self.__encoder = None` ao término da task RTP (`aiortc/rtcrtpsender.py:593-594`) e `encoder_instances_alive=0` em todos os ciclos; portanto, retenção de NVENC/VRAM/`av.CodecContext` NÃO foi evidenciada neste cenário sintético CPU e exige medição direta com `h264_nvenc` real em host livre.
- **Ação recomendada (Codex):** Encaminhar ao Codex: usar `weakref.ref(sender)` ou limpar hooks monkeypatched (`_next_encoded_frame`, `_handle_rtcp_packet`, `_send_rtp`) em `WebRtcHub._close_peer()` para liberar objetos `RTCRtpSender` sem depender de GC cíclico; medir separadamente liberação de `h264_nvenc` real quando houver janela autorizada em host livre.

### STAB-274-04 — [MEDIO] DirectLink.stop()/PsnLink.stop() não encerram event loop nem thread daemon 'remoteplay-loop' ao trocar método do console
- **Referências:** `agent/consoleagent/links.py:353-358`, `agent/consoleagent/links.py:610-626`, `agent/consoleagent/links.py:989-1000`, `agent/consoleagent/server.py:133-167`
- **Relacionado:** AUD-023
- **Evidência:** `DirectLink._ensure_loop()` (links.py:353-358) cria `asyncio.new_event_loop()` e thread daemon `remoteplay-loop`. Nem `DirectLink.stop()` (links.py:610-626) nem `PsnLink.stop()` (links.py:989-1000) param o loop ou fazem `join()` da thread. Quando `server.py:133-167` troca o método de um console (`direct`/`psn`/`chiaki`) e substitui `runtimes[console_id]`, o loop anterior, sua thread e o par de sockets internos do selector permanecem abertos até o término do processo.
- **Ação recomendada (Codex):** Encaminhar ao Codex: adicionar método explícito `close_loop()` chamado em `server.py:138-167` ao substituir um `ConsoleRuntime`, parando `self._loop` (`call_soon_threadsafe(loop.stop)`), fechando-o e fazendo `join()`.

### STAB-274-05 — [BAIXO] Task fire-and-forget no fechamento de DataChannel, timers empilháveis em retry ocioso e mapas sem poda
- **Referências:** `agent/consoleagent/webrtc.py:611-613`, `agent/consoleagent/runtime.py:879-895`, `agent/consoleagent/webrtc.py:543`, `agent/consoleagent/server.py:71-79`
- **Relacionado:** BUG-0107
- **Evidência:** `_control_closed` (webrtc.py:611-613) cria `asyncio.create_task(entry['control'].stop())` sem referência ou callback de exceção; `_schedule_idle_release` (runtime.py:879-895) cria novo `threading.Timer(15.0, ...)` sem cancelar timer anterior em falhas repetidas de `disconnect_if_idle`; `_negotiating` (webrtc.py:543) e `runtimes`/`kinds`/`lease_commands` (server.py:71-79) nunca removem chaves obsoletas (estável para 5 consoles fixos, mas cresce se houver IDs efêmeros).
- **Ação recomendada (Codex):** Encaminhar ao Codex: guardar referência + done callback da task em `_control_closed`, deduplicar/cancelar timer anterior em `_schedule_idle_release` e manter poda defensiva caso consoles sejam removidos.

### Proteções existentes confirmadas na auditoria

| Área | Referência | Comportamento confirmado |
|---|---|---|
| Retenção fail-closed em falha de stop de link | `agent/consoleagent/links.py:610-625, 989-1000` | `DirectLink.stop()` e `PsnLink.stop()` preservam `self.device` e `self._connection` quando `_shutdown_device`/`_stop_remote` falham ou expiram, levantando `LinkError`. |
| Retenção de peer em `_closing` e `peers` em falhas iniciais | `agent/consoleagent/webrtc.py:815-822, 888-895` | `WebRtcHub.close()` mantém o peer em `self.peers` se `control_stop_task` expirar e mantém `entry` em `self._closing` se `close`/`dispose` falharem. |
| Revogação imediata de vídeo, áudio e RTP/NACK | `agent/consoleagent/webrtc.py:69-107` | `guard_track` e `guard_transport` cortam `recv()` e `_send_rtp()` (inclusive retransmissões NACK) assim que `media_allowed()` retorna `False`. |
| Buffers de áudio e histórico de sessões limitados | `agent/consoleagent/links.py:1168-1326; agent/consoleagent/runtime.py:372,1914-1915` | `FrameReceiver` limita áudio em `deque(maxlen=50)` e teto de 120 ms (trim para 20 ms); `_retired_sessions` tem teto de 2048 e `_console_error_outages` de 100. |

---

## 3. Telemetria Detalhada dos Cenários Automatizados

### 3.1 Rotação de 5 Sessões (`five_session_rotation`)

| Momento | Peers Ativos | `_closing` | Tasks Asyncio | Threads Python | Threads OS | Sockets Inet | Handles/FDs | Buffers | Encoders Vivos | RSS (MB) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `baseline` | 0 | 0 | 3 | 13 | 36 | 4 | 326 | 0 | 0 | 103.90 |
| `cycle_1_peak_active` | 5 | 0 | 67 | 21 | 140 | 24 | 474 | 11 | 0 | 146.23 |
| `cycle_1_post_close_before_gc` | 0 | 0 | 3 | 13 | 76 | 4 | 366 | 0 | 0 | 119.88 |
| `cycle_1_post_close_after_gc` | 0 | 0 | 3 | 13 | 36 | 4 | 326 | 0 | 0 | 111.14 |
| `cycle_2_peak_active` | 5 | 0 | 67 | 21 | 140 | 24 | 474 | 11 | 0 | 147.54 |
| `cycle_2_post_close_before_gc` | 0 | 0 | 3 | 13 | 76 | 4 | 366 | 0 | 0 | 123.49 |
| `cycle_2_post_close_after_gc` | 0 | 0 | 3 | 13 | 36 | 4 | 326 | 0 | 0 | 113.08 |
| `cycle_3_peak_active` | 5 | 0 | 66 | 21 | 140 | 24 | 474 | 11 | 0 | 148.57 |
| `cycle_3_post_close_before_gc` | 0 | 0 | 3 | 13 | 76 | 4 | 366 | 0 | 0 | 121.10 |
| `cycle_3_post_close_after_gc` | 0 | 0 | 3 | 13 | 36 | 4 | 326 | 0 | 0 | 111.34 |

- **Status da rotação:** **PASSOU (3 ciclos sinteticos em loopback, sem PS5 fisico)** (não comprova ausência de drift em 30min/2h/4h nem comportamento em NVENC/PS5 físico).
- **Observação de ciclo de referência (`observe_sender`/`observe_network`):** `senders_retained_before_gc_cumulative=18`, `senders_alive_after_final_gc=0`. Ciclo de referência forte em observe_sender/observe_network (media_telemetry.py:182,412) retém RTCRtpSender até ciclo de GC geracional; liberado após gc.collect().
- **Tendência RSS pós-ciclo:** `+2.4260 MB/ciclo` (delta total `+7.44 MB`, violações: `[]`).

### 3.2 Simulação de Falha de Fechamento (`stuck_close_failure`)

| Caso | Resultado | Detalhe |
|---|---|---|
| B2 — `pc.close()` travado + `transport.stop()` falhando | **PASSOU** | `confirm_closed` levantou erro, referência mantida em `_closing` (`peers_closing=1`), detector de vazamento reprovou corretamente |
| B3 — Retry após falha transitória em `transport_disposal` | **DEFEITO REAL REPRODUZIDO** | `webrtc.py:839-858`: `dispose_calls` permaneceu `2 -> 2` e peer ficou preso em `_closing` mesmo após recuperação do transporte |
| B4 — `pc.close()` travado + `dispose()` bem-sucedido | **PASSOU** | Listeners removidos e `_closing` limpo, porém `peer_close_task_still_pending=True` (`webrtc.py:849-895`) |
| B5 — `control.stop()` em timeout | **PASSOU** | Timeout propagado e peer preservado em `hub.peers` sem descarte prematuro |
| B6 — `DirectLink.stop()` e `PsnLink.stop()` em timeout | **PASSOU** | `LinkError` levantado preservando `DirectLink.device` e `PsnLink._connection` |

### 3.3 Regressão de Isolamento de Privacidade e Áudio (5 Sessões)

| Console | Freq. Injetada (Hz) | Freq. Dominante Observada (Hz) | RMS | Maior Razão de Cross-Talk | Isolado |
|---|---:|---:|---:|---:|---|
| `console-ps5-01` | 500.0 | 500.0 | 8485.1 | 0.000000 | SIM |
| `console-ps5-02` | 1100.0 | 1100.0 | 8485.3 | 0.000003 | SIM |
| `console-ps5-03` | 1700.0 | 1700.0 | 8485.3 | 0.000002 | SIM |
| `console-ps5-04` | 2300.0 | 2300.0 | 8485.3 | 0.000005 | SIM |
| `console-ps5-05` | 2900.0 | 2900.0 | 8485.3 | 0.000002 | SIM |

- **Revogação (`guard_track` + `guard_transport`):** áudio bloqueado=`True`, RTP bloqueado=`True`, pacotes após revogação=`0`.
- **Zero bleed pós-rotação no mesmo console:** `passed=True` (RMS inicial do jogador 2 = `0.0`).
- **Risco real de fallback multi-console (`webrtc.py:755-764`):** `risk_confirmed=True` (`ChiakiLink.audio_track()` e `DirectLink().audio_track()` sem receiver retornam `None`, disparando fallback para `LoopbackAudioTrack` global do Windows).

---

## 4. Etapas Prolongadas e Bancada Física (BLOQUEADAS)

Nenhuma etapa prolongada ou física foi simulada como aprovada (`hardware_validated=False`, `long_windows_validated=False`). Todas permanecem explicitamente **BLOQUEADAS** até janela dedicada, host livre de `ConsoleAgent` e autorização explícita do owner:

| Etapa | Duração | Sessões | Status | Gate Obrigatório |
|---|---:|---:|---|---|
| `30min` | 1800 s | 5 | **BLOQUEADO / PENDENTE DE HARDWARE E JANELA AUTORIZADA** | `PERF_QA_OPT_IN=1 + PERF_STABILITY_LONG_AUTH=30m (ou 1) + host livre sem ConsoleAgent` |
| `2h` | 7200 s | 5 | **BLOQUEADO / PENDENTE DE HARDWARE E JANELA AUTORIZADA** | `PERF_QA_OPT_IN=1 + PERF_STABILITY_LONG_AUTH=2h (ou 1) + host livre sem ConsoleAgent` |
| `4h` | 14400 s | 5 | **BLOQUEADO / PENDENTE DE HARDWARE E JANELA AUTORIZADA** | `PERF_QA_OPT_IN=1 + PERF_STABILITY_LONG_AUTH=4h (ou 1) + host livre sem ConsoleAgent` |
| `bancada_fisica_5_ps5` | N/A (físico) | 5 | **BLOQUEADO / PENDENTE DE HARDWARE E JANELA AUTORIZADA** | `PERF_QA_OPT_IN=1 + PERF_STABILITY_LONG_AUTH=1 + PERF_STABILITY_PHYSICAL_BENCH_AUTH=1 + 5 consoles PS5 físicos em bancada autorizada pelo owner` |

---

## 5. Comentário Pronto para o Trello (não postado automaticamente)

```markdown
**Card #274 — QA Estabilidade Prolongada e Recuperação de Recursos (5 Sessões PS5)**

**1. Escopo executado (QA isolado, sem produção e sem PS5 físico):**
- Rotação 5 sessões (3 ciclos × 5 sessões + 3 reconexões mid-session, `iceServers=[]`, CPU `libx264` 0 GPU): **PASSOU (3 ciclos sinteticos em loopback, sem PS5 fisico)** (pós-GC: peers=0, `_closing`=0, delta tasks=0, delta threads Python=0, buffers=0, encoders=0, delta RSS=+7.44 MB, slope=+2.426 MB/ciclo).
- Falha de fechamento (`close` travado / timeout): **PASSOU (detecção + retenção confirmadas)** — referências ativas preservadas em `_closing`, `peers`, `DirectLink.device` e `PsnLink._connection`; defeito real reproduzido em `agent/consoleagent/webrtc.py:839-858`.
- Isolamento de privacidade e áudio (5 sessões simultâneas + revogação + rotação): **PASSOU** (0 cross-talk espectral entre 5 trilhas `ReceiverAudioTrack`, corte imediato em `guard_track`/`guard_transport`, 0 vazamento pós-rotação).
- Loopback controlado com guarda de host (`assert_host_ready_for_benchmark`): **BLOCKED** — `[BLOQUEADO POR SEGURANÇA] Processo ativo de console/ConsoleAgent detectado no host (pid=<anonimizado>, name='python.exe'). Aborte para proteger jogadores.` (correto: guarda fail-closed detectou processo compatível com `ConsoleAgent` por nome/cmdline no host; carga GPU/pesada não disparada).

**2. Achados da auditoria somente leitura em `agent/consoleagent/` (para encaminhar ao Codex — produto não alterado):**
- **[ALTO] STAB-274-01** (`agent/consoleagent/webrtc.py:755-764`, `agent/consoleagent/webrtc.py:320-386`): Fallback silencioso para LoopbackAudioTrack (saída global do PC) quando link.audio_track() retorna None.
- **[ALTO] STAB-274-02** (`agent/consoleagent/webrtc.py:836-862`, `agent/consoleagent/webrtc.py:885-912`): Task falha de transport_disposal (e control_stop_task) fica em cache permanente impedindo retry em confirm_closed().
- **[BAIXO/MEDIO] STAB-274-03** (`agent/consoleagent/media_telemetry.py:182`, `agent/consoleagent/media_telemetry.py:412`): Ciclo de referência forte em observe_sender/observe_network retém RTCRtpSender até GC cíclico (NVENC não evidenciado).
- **[MEDIO] STAB-274-04** (`agent/consoleagent/links.py:353-358`, `agent/consoleagent/links.py:610-626`): DirectLink.stop()/PsnLink.stop() não encerram event loop nem thread daemon 'remoteplay-loop' ao trocar método do console.
- **[BAIXO] STAB-274-05** (`agent/consoleagent/webrtc.py:611-613`, `agent/consoleagent/runtime.py:879-895`): Task fire-and-forget no fechamento de DataChannel, timers empilháveis em retry ocioso e mapas sem poda.

**3. Etapas BLOQUEADAS / PENDENTES (nunca aprovadas por mock — card não validado em hardware físico nem janelas longas):**
- `30min`, `2h`, `4h` (gate `PERF_STABILITY_LONG_AUTH`) e **bancada física com 5 PS5 reais** (`PERF_STABILITY_PHYSICAL_BENCH_AUTH`): **BLOQUEADO / PENDENTE DE HARDWARE E JANELA AUTORIZADA** (`approved=False`, `mock_approved=False`).

Relatório completo: `tests/performance/reports/RELATORIO_ESTABILIDADE_5_SESSOES.md` e `agent_stability_5sessions.json`.
```
