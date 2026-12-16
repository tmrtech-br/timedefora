# #363 — Imagem PS5, fase 2 (Qualidade 1080p30 x Fluidez 720p60)

Tudo atras de flags por console (`video_quality_experiment` no config local do agente), **padrao desligado**.
Com as flags desligadas o comportamento e identico ao da fase 1 (#358). Area sensivel: pipeline de video.

## Novas opcoes (ambas `false` por padrao)

| Opcao | Efeito |
|---|---|
| `fast_start` | Em rota ICE **direta** saudavel o piso do alvo e o teto efetivo da sessao (`min(painel, experimento)`). O encoder abre ja no teto, sem a rampa lenta do REMB. Largada: aceita RR/RTT ainda ausentes por 10 s; depois exige RR sem perda, fresco (<=3 s) e RTT <= 20 ms. Perda, NACK, PLI ou FIR derrubam o piso e ele so volta apos 8 s limpos (histerese). TURN/relay nunca recebe o piso. |
| `stable_fps` | O `FpsController` (60 -> 30) so cai por REMB baixo se ele durar 8 s abaixo de 3,5 Mbps (padrao: 2 s abaixo de 5 Mbps) e ignora dips de REMB enquanto a rota direta estiver saudavel. Perda de pacotes continua derrubando para 30. Requer `video_fps_adaptive_enabled`. |

## Achados (logs de 15/12, `agent-tecnico.log`)

1. **Teto (item a).** Na `main` atual o `video_max_kbps` do agente **nao** prende o experimento: o caminho `quality_on` faz `min(ceiling, painel)` e o ramo `min(..., self.max_kbps)` (`webrtc.py`, `ps5_h264 and not quality_on`) so vale sem experimento. O alvo preso em 6000 vem do `max_kbps` da oferta (`player_video_max_kbps` do painel) e do teto de 720p30 (`QualityExperiment.ceiling` = 6000). Teste novo trava o contrato: `test_effective_ceiling_is_min_panel_experiment_not_agent` (agente 6000/4000, painel 8000..sem teto).
2. **Rampa lenta (item b).** 21:54:39 alvo 2,6 Mbps -> 21:54:59 6 Mbps (REMB do Chrome). Cada degrau do alvo reconfigura o NVENC e o FFmpeg **forca IDR** na reconfiguracao.
3. **Freezes no 1080p30 (item c).** Reconfiguracoes de taxa em 21:56:45, 21:56:55, 21:57:20 e 21:57:30 (`quality_experiment_rate`: 5,5->4,2->6,0->4,5->5,9 Mbps) coincidem com o ciclo de sonda do Chrome: a banda estimada cai de ~11 Mbps para ~5 Mbps a cada ~50 s (`banda_estimada_ultima_bps`), com 0% perda e RTT 3-5 ms. Cada queda >=20% fora da janela de 10 s reconfigura -> IDR de 1080p (quadro grande) -> rajada que enche o jitter buffer do navegador (~100 ms) e congela. `fast_start` elimina esse ciclo na rota direta (piso no teto = sem reconfiguracao).
   - Fator adicional, **a montante do agente**: 33 "Corrupt Frame Notification" (PS5 -> agente) no 1080p e 2 avisos "Fila UDP do console cheia" (101 pacotes) logo no inicio (21:54:38-49); no 720p60 nao houve nenhum. A fonte 1080p pede 15 Mbps ao PS5. Isso nao e corrigivel no encoder; vai para investigacao (tamanho da fila UDP do `remoteplay.remote.stun`, `remoteplay-loop` a ~83% de 1 nucleo no `perf_summary`).
4. **FPS cai para 30 (720p60).** 21:45:46: `banda_estimada` 11,4 -> 6,1 Mbps (dip de sonda) abaixo do `down_bps` de 5 Mbps por 2 s -> `FpsController` vai a 30 -> `idrs_forcados=1`, `encoder_recriacoes=1` (mudanca de taxa recria o encoder). `stable_fps` corrige.
5. **Mouse "preso" (latencia de entrada).** O canal de controle e SCTP separado do video, mas compartilha o mesmo transporte DTLS/ICE: durante a rajada de IDR o jitter buffer do navegador sobe e o quadro exibido fica ~100 ms atrasado em relacao ao cursor; combinado com os congelamentos acima isso explica "preso" sem que o `input.timing` do agente mostre atraso (`console_send_interval` p95 219 ms e o ritmo do PS5, `input_lock_wait` p95 0 ms). Metrica de ponta a ponta continua sendo `performance_csv_control_internal` (nao ha input-to-photon sem hardware). **Hipotese a validar** com o owner (sem sessao real aqui): repetir 1080p30 com `fast_start` e comparar freezes/IDRs/jitter.
6. **Custo do 1080p30.** encode p95 13-22 ms, GPU ~30%, NVENC ~17% (GTX 1650).

## Proposta (item d, nao implementada)

Modo por console **"Qualidade (1080p30)" x "Fluidez (720p60)"**: um unico campo `video_profile` do cadastro do console (`quality` | `fluidity` | ausente = legado) que o backend traduz no mesmo `video_quality_experiment` local: `quality` => `source_resolution=1080p, fast_start, max_kbps>=8000`; `fluidity` => `source_resolution=inherit, perfil main 4d001f, 6000, stable_fps` + `video_fps_adaptive_enabled`. Mudanca so entre sessoes (nao no meio), com UI de duas opcoes no painel do console. Implementar apenas apos validar `fast_start`/`stable_fps` em sessao real.

## Benchmark offline de 5 sessoes (item e) — `tools/bench_card363_sessions.py`

NVENC real, cena sintetica, GTX 1650 compartilhada com o host (recusa rodar se GPU > 50% / NVENC > 30% no inicio), 10 s cada, cbr:

| Perfil | Sessoes | FPS/sessao | Mbps/sessao | encode p50 / p95 / p99 (ms) | GPU pico | NVENC pico | VRAM pico |
|---|---|---|---|---|---|---|---|
| 1080p30 @8 Mbps | 5 | 30,0 (todas) | 8,5 | 5,2 / 13,7 / 16,0 | 19% | 69% | 1412 MiB |
| 720p60 @6 Mbps | 5 | 60,0 (todas) | 6,3 | 2,9 / 5,0 / 7,0 | 21% | 67% | 1337 MiB |

5 sessoes cabem no NVENC (pico ~70%) e no orcamento de quadro (p99 < 33 ms no 1080p30); no 720p60 56 de ~3000 quadros atrasaram >1 quadro (relogio do bench/Windows, p99 7 ms). Limite: so encode — nao inclui captura/decodificacao do PS5 nem CPU de 5 sessoes reais (o `perf_summary` mostrou 83% de um nucleo so para 1 sessao 1080p). Nao e prova de 5 jogadores reais.
