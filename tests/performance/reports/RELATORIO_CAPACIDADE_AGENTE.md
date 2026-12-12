# Relatório de Capacidade Simulada do Agente e Streaming PS5 (Metodologia Corrigida — Card #264)

**Alvo:** `ConsoleAgent` (`agent/consoleagent/video_encoder.py` + `aiortc` 1.17.0 + `PyAV` 19.0.2 + `asyncio`)  
**Hardware do host de QA:** Windows 11, CPU 8 núcleos lógicos, 16 GiB RAM, GPU NVIDIA GeForce GTX 1650 (4096 MiB VRAM, driver `621.47`)  
**Comando reproduzível:**
```powershell
$env:PERF_QA_OPT_IN="1"
$env:PERF_AGENT_MAX_SESSIONS="6"
E:\LocadoraOnline\_envs\agent-win313\Scripts\python.exe -u tests/performance/agent/test_agent_capacity_sim.py `
  --compare --fps-list 30,60 --max-sessions 6 --duration 10 --warmup 2 --cooldown 1.0 --repeats 2 --bitrate-kbps 4000
```

**Relatórios JSON separados (schema v2, `methodology_violations: []` em todos):**
- Comparativo consolidado: [agent_capacity_comparison.json](agent_capacity_comparison.json)
- `libx264` 720p30: [agent_capacity_libx264_30fps.json](agent_capacity_libx264_30fps.json) | [agent_fps_libx264_30fps.svg](agent_fps_libx264_30fps.svg) | [agent_encode_latency_libx264_30fps.svg](agent_encode_latency_libx264_30fps.svg)
- `libx264` 720p60: [agent_capacity_libx264_60fps.json](agent_capacity_libx264_60fps.json) | [agent_fps_libx264_60fps.svg](agent_fps_libx264_60fps.svg) | [agent_encode_latency_libx264_60fps.svg](agent_encode_latency_libx264_60fps.svg)
- `NVENC` (`h264_nvenc`) 720p30: [agent_capacity_nvenc_30fps.json](agent_capacity_nvenc_30fps.json) | [agent_fps_nvenc_30fps.svg](agent_fps_nvenc_30fps.svg) | [agent_encode_latency_nvenc_30fps.svg](agent_encode_latency_nvenc_30fps.svg)
- `NVENC` (`h264_nvenc`) 720p60: [agent_capacity_nvenc_60fps.json](agent_capacity_nvenc_60fps.json) | [agent_fps_nvenc_60fps.svg](agent_fps_nvenc_60fps.svg) | [agent_encode_latency_nvenc_60fps.svg](agent_encode_latency_nvenc_60fps.svg)

> **Aviso obrigatório:** Este ensaio utilizou **sessões simuladas** em loopback local `aiortc` (`RTCConfiguration(iceServers=[])`, sem STUN externo) com quadros procedurais 1280×720 de gameplay, sem PS5 físico, sem Chiaki e sem capturadora HDMI. **NÃO comprova capacidade física de consoles PS5 reais em produção.**
>
> **Aviso estatístico (`n = 2` repetições):** Os resultados abaixo foram coletados com **`n = 2` repetições** por patamar (onde `mediana = média`). Nos pontos de saturação a variância entre repetições é alta (por exemplo, `NVENC 60 FPS` com 5 sessões variou de `36,96` a `59,97` rx FPS; com 6 sessões, de `23,86` a `34,85`; `libx264 30 FPS` com 6 sessões, de `19,54` a `29,99`). Portanto, **todos os cortes de capacidade deste relatório são indicativos (baixa confiança estatística)**; as tabelas abaixo expõem explicitamente os intervalos `[min–max]` e recomenda-se **`>= 5` repetições** por patamar em futuras rodadas (em janela livre de concorrência no host).

---

## 1. Correções Metodológicas (Card #264 vs Relatório Anterior)

O relatório anterior (`0eb32f3`) apresentava falhas estruturais agora corrigidas e auditadas automaticamente (`validate_benchmark_report`):

| Defeito anterior | Causa raiz identificada | Correção aplicada |
|---|---|---|
| FPS médio de **41,86–54,33** em ensaio declarado como 720p30 | Consumidor duplo na mesma track (`pc_send.addTrack` + `encode_loop` chamando `track.recv()`); relógio `_start` iniciado no `__init__` antes do handshake SDP (causando rajada de catch-up); denominador usando duração nominal em vez da efetiva. | Consumidor único (`RTCRtpSender`), `StrictFramePacer` monotônico por slot (pula slots perdidos sem rajada), resolução de timer de 1 ms no Windows, denominador em `effective_duration_s` (~10,000 s). Resultado: **máximo 30,00 FPS @ 30 e 60,00 FPS @ 60**. |
| Upload **0,051–0,242 Mbps** (não representa gameplay) | Quadro estático uniforme (`np.full` + retângulo fixo), comprimido a ~150 B/frame; H.264 nem era negociado no `pc_send` (negociava VP8 em paralelo) e faltava `frame_rate_source`. | `GameplayFramePool` determinístico (`seed=264`, 90 quadros 720p YUV420p, `luma_std=38,42`, `temporal_mad_mean=43,05`, movimento de câmera, sprites, HUD animado e cortes de cena) + `setCodecPreferences(H264)` + `frame_rate_source`. Resultado: **~4,0–4,15 Mbps/sessão** (~24,5 Mbps em 6 sessões). |
| RAM crescendo **75,44 → 2.784,17 MB** | `pc_recv` não consumia `RemoteStreamTrack.recv()`, acumulando todos os quadros YUV decodificados na fila ilimitada `RemoteStreamTrack._queue`; sem limpeza/GC entre patamares. | Drenagem ativa do receptor, fechamento explícito de peers/encoders, `gc.collect()` + cooldown de 1,0 s e medição de `ram_retained_delta_mb`. Resultado: **242–418 MB** (`libx264`) e **371–1.002 MB** (`NVENC`). |
| Apenas 6 s sem warm-up, sem repetições, sem `NVENC`, misturando latência com vazão | Janela curta poluída por cold-start (`encode_max=397,87 ms`), sem separação entre produzidos/codificados/enviados/recebidos, sem métricas de fila/descarte e sem teste de `NVENC`. | Warm-up de 2,0 s excluído das métricas + janela efetiva de 10,0 s + 2 repetições/patamar + filas limitadas (`maxsize=2`) + descarte por estágio (`pacer`/`queue`/`encoder`/`rx`) + separação explícita entre latência de encode (`p95`/`p99` vs orçamento `33,33 ms` / `16,67 ms`) e vazão (`FPS`/`Mbps`) + probe e auditoria real de `h264_nvenc` (sem simular sucesso). |

---

## 2. Resultados — 720p @ 30 FPS (Orçamento por quadro: 33,33 ms)

### 2.1 `libx264` (CPU, `preset=veryfast`, `bitrate=4000 kbps`) — Mediana e `[min–max]` de `n=2` repetições (10 s efetivos cada; indicativo)

| Sessões | Codec Efetivo | FPS Prod / Enc / Sent | Rx FPS Med `[min–max]` | Encode P95 (ms) `[min–max]` | Encode P99 (ms) `[min–max]` | > 33,33ms (%) | Drops Med `[min–max]` | Upload Total (Mbps) | CPU Host `[min–max]` | RAM Pico (MB) | Loop P95 (ms) |
|---:|---|---|---|---:|---:|---:|---|---:|---|---:|---:|
| 1 | `libx264` | 30,00 / 30,00 / 30,00 | 30,00 `[30,00–30,00]` | 4,32 `[4,27–4,37]` | 5,04 `[5,00–5,08]` | 0,00% | 0,0 `[0–0]` | 4,010 | 13,80% `[11,15–16,46%]` | 241,88 | 1,68 |
| 2 | `libx264` | 30,00 / 30,00 / 30,00 | 30,00 `[30,00–30,00]` | 7,00 `[6,90–7,11]` | 7,67 `[7,44–7,90]` | 0,00% | 0,0 `[0–0]` | 8,083 | 25,20% `[22,59–27,82%]` | 271,20 | 1,80 |
| 3 | `libx264` | 30,00 / 30,00 / 30,00 | 30,00 `[30,00–30,00]` | 9,38 `[9,34–9,43]` | 10,68 `[10,46–10,89]` | 0,00% | 0,0 `[0–0]` | 12,174 | 33,06% `[30,11–36,01%]` | 298,29 | 1,97 |
| 4 | `libx264` | 30,00 / 30,00 / 30,00 | 30,00 `[30,00–30,00]` | 12,25 `[12,11–12,39]` | 13,35 `[13,30–13,40]` | 0,00% | 0,0 `[0–0]` | 16,270 | 43,51% `[40,63–46,39%]` | 329,70 | 2,23 |
| 5 | `libx264` | 30,00 / 30,00 / 30,00 | 30,00 `[30,00–30,00]` | 14,87 `[14,81–14,93]` | 16,23 `[16,11–16,35]` | 0,00% | 0,0 `[0–0]` | 20,392 | 53,10% `[51,51–54,70%]` | 364,73 | 3,42 |
| 6 | `libx264` | 29,99 / 29,99 / 29,99 | **24,77*** `[19,54–29,99]` | 18,48 `[17,64–19,31]` | 21,04 `[20,44–21,63]` | 0,00% | 313,5* `[0–627]` | 24,508 | 63,53% `[62,08–64,99%]` | 400,60 | 13,90 |

\*Em 6 sessões `libx264` 30 FPS: rep 1 teve `received_fps=19,54` (627 drops em `transport_or_rx`, `e2e_p95=3.877 ms`) enquanto rep 2 manteve `29,99 FPS` com 0 drops — indicando entrada na zona de contenção de CPU/loopback (alta variância com `n=2`, exigindo `>= 5` repetições para corte estatístico robusto).

### 2.2 `NVENC` (`h264_nvenc` real verificado em 6/6 sessões, 0 fallbacks) — Mediana e `[min–max]` de `n=2` repetições (indicativo)

| Sessões | Codec Efetivo (GPU) | FPS Prod / Enc / Sent | Rx FPS Med `[min–max]` | Encode P95 (ms) `[min–max]` | Encode P99 (ms) `[min–max]` | > 33,33ms (%) | Drops Med `[min–max]` | Upload Total (Mbps) | CPU Host `[min–max]` | RAM Pico (MB) | VRAM Pico (MiB) |
|---:|---|---|---|---:|---:|---:|---|---:|---|---:|---:|
| 1 | `h264_nvenc` (1/1) | 30,00 / 30,00 / 30,00 | 30,00 `[30,00–30,00]` | 7,37 `[7,27–7,46]` | 7,64 `[7,64–7,64]` | 0,00% | 0,0 `[0–0]` | 4,032 | 10,45% `[6,76–14,14%]` | 370,57 | 71 |
| 2 | `h264_nvenc` (2/2) | 30,00 / 30,00 / 30,00 | 30,00 `[29,99–30,00]` | 9,56 `[9,45–9,68]` | 10,12 `[10,01–10,24]` | 0,00% | 0,0 `[0–0]` | 8,111 | 20,01% `[16,47–23,55%]` | 492,01 | 153 |
| 3 | `h264_nvenc` (3/3) | 29,95 / 29,95 / 29,95 | 29,95 `[29,90–30,00]` | 13,37 `[12,94–13,80]` | 21,20 `[13,38–29,01]` | 0,23% | 1,5 `[0–3]` | 12,159 | 35,31% `[22,53–48,09%]` | 619,35 | 224 |
| 4 | `h264_nvenc` (4/4) | 30,00 / 30,00 / 30,00 | 30,00 `[30,00–30,00]` | 15,31 `[15,21–15,41]` | 16,09 `[15,75–16,44]` | 0,00% | 0,0 `[0–0]` | 16,239 | 21,29% `[20,88–21,69%]` | 741,88 | 295 |
| 5 | `h264_nvenc` (5/5) | 30,00 / 30,00 / 30,00 | 30,00 `[30,00–30,00]` | 16,85 `[16,70–17,00]` | 19,07 `[19,00–19,13]` | 0,04% | 0,0 `[0–0]` | 20,367 | 28,01% `[26,62–29,40%]` | 868,28 | 366 |
| 6 | `h264_nvenc` (6/6) | **30,00 / 30,00 / 30,00** | **30,00** `[30,00–30,00]` | 19,07 `[19,03–19,10]` | 22,12 `[21,86–22,38]` | 0,00% | **0,0** `[0–0]` | 24,608 | **41,77%** `[41,04–42,51%]` | 990,74 | 436 |

---

## 3. Resultados — 720p @ 60 FPS (Orçamento por quadro: 16,67 ms)

### 3.1 `libx264` (CPU, `preset=veryfast`, `bitrate=4000 kbps`) — Mediana e `[min–max]` de `n=2` repetições (indicativo)

| Sessões | Codec Efetivo | FPS Prod / Enc / Sent | Rx FPS Med `[min–max]` | Encode P95 (ms) `[min–max]` | Encode P99 (ms) `[min–max]` | > 16,67ms (%) | Drops Med `[min–max]` | Upload Total (Mbps) | CPU Host `[min–max]` | RAM Pico (MB) | Loop P95 (ms) |
|---:|---|---|---|---:|---:|---:|---|---:|---|---:|---:|
| 1 | `libx264` | 59,99 / 59,99 / 59,99 | 59,99 `[59,99–59,99]` | 4,05 `[3,81–4,30]` | 4,80 `[4,51–5,10]` | 0,00% | 0,0 `[0–0]` | 4,101 | 22,54% `[18,10–26,98%]` | 252,67 | 1,68 |
| 2 | `libx264` | 60,00 / 60,00 / 60,00 | 60,00 `[60,00–60,00]` | 6,89 `[6,60–7,19]` | 7,82 `[7,51–8,12]` | 0,00% | 0,0 `[0–0]` | 8,165 | 43,56% `[41,86–45,26%]` | 281,72 | 1,90 |
| 3 | `libx264` | 59,99 / 59,99 / 59,99 | 59,99 `[59,99–60,00]` | 9,07 `[8,84–9,31]` | 10,58 `[10,08–11,08]` | 0,03% | 0,0 `[0–0]` | 12,209 | 58,34% `[56,32–60,36%]` | 310,12 | 2,04 |
| 4 | `libx264` | 59,73 / 59,73 / 59,73 | **33,10** `[32,23–33,98]` | 12,71 `[12,60–12,82]` | 14,64 `[14,42–14,87]` | 0,13% | **1.075,0** `[1.040–1.110]` | 16,185 | 77,17% `[76,33–78,02%]` | 355,33 | 13,41 |
| 5 | `libx264` | 55,99 / 53,28 / 53,28 | **16,91** `[16,76–17,05]` | 13,61 `[13,61–13,61]` | 16,54 `[16,24–16,83]` | 0,51% | **2.154,0** `[2.147–2.161]` | 18,026 | 79,64% `[79,10–80,17%]` | 392,92 | 17,57 |
| 6 | `libx264` | 42,70 / 41,68 / 41,68 | **11,45** `[10,44–12,46]` | 16,07 `[15,32–16,83]` | **20,91** `[19,03–22,80]` | 3,15% | **2.912,0** `[2.851–2.973]` | 17,075 | **85,20%** `[80,95–89,46%]` | 417,60 | 25,20 |

### 3.2 `NVENC` (`h264_nvenc` real verificado em 6/6 sessões, 0 fallbacks) — Mediana e `[min–max]` de `n=2` repetições (indicativo)

| Sessões | Codec Efetivo (GPU) | FPS Prod / Enc / Sent | Rx FPS Med `[min–max]` | Encode P95 (ms) `[min–max]` | Encode P99 (ms) `[min–max]` | > 16,67ms (%) | Drops Med `[min–max]` | Upload Total (Mbps) | CPU Host `[min–max]` | RAM Pico (MB) | VRAM Pico (MiB) |
|---:|---|---|---|---:|---:|---:|---|---:|---|---:|---:|
| 1 | `h264_nvenc` (1/1) | 59,99 / 59,99 / 59,99 | 59,99 `[59,99–60,00]` | 7,22 `[7,08–7,37]` | 7,50 `[7,42–7,58]` | 0,00% | 0,0 `[0–0]` | 4,146 | 22,18% `[22,17–22,19%]` | 377,18 | 83 |
| 2 | `h264_nvenc` (2/2) | 60,00 / 60,00 / 60,00 | 60,00 `[60,00–60,00]` | 9,37 `[9,26–9,48]` | 9,98 `[9,70–10,27]` | 0,04% | 0,0 `[0–0]` | 8,358 | 29,21% `[27,29–31,14%]` | 497,33 | 153 |
| 3 | `h264_nvenc` (3/3) | 59,99 / 59,99 / 59,99 | 59,99 `[59,99–60,00]` | 12,39 `[12,23–12,55]` | 13,22 `[13,19–13,25]` | 0,00% | 0,0 `[0–0]` | 12,530 | 38,30% `[36,59–40,02%]` | 621,26 | 224 |
| 4 | `h264_nvenc` (4/4) | 59,94 / 59,92 / 59,92 | **58,31** `[56,67–59,95]` | 12,55 `[11,57–13,53]` | 14,62 `[13,47–15,77]` | 0,10% | 66,5 `[1–132]` | 16,673 | 51,06% `[44,79–57,34%]` | 748,33 | 295 |
| 5 | `h264_nvenc` (5/5) | 59,31 / 59,31 / 59,31 | **48,47*** `[36,96–59,97]` | 10,21 `[9,71–10,71]` | 12,26 `[11,81–12,71]` | 0,01% | 575,5* `[0–1.151]` | 20,619 | 43,80% `[33,63–53,97%]` | 872,12 | 366 |
| 6 | `h264_nvenc` (6/6) | 59,45 / 59,45 / 59,45 | **29,36*** `[23,86–34,85]` | 8,97 `[8,52–9,42]` | 11,10 `[11,00–11,19]` | 0,00% | 1.837,5* `[1.508–2.167]` | 24,751 | 39,05% `[32,32–45,79%]` | 1.001,83 | 436 |

\*Em 5–6 sessões `NVENC` @ 60 FPS, o lado emissor (`produced`/`encoded`/`sent`) manteve **59,31–59,45 FPS** e `enc_p95` de **8,97–10,21 ms** (0% acima do orçamento de 16,67 ms, `nvidia-smi` confirmando 6 sessões NVENC ativas com ~1,14 ms de latência pura de GPU), sendo `sent_fps` medido no gancho `_send_rtp` em loopback local (não em rede real). A queda acentuada de `received_fps` (`[36,96–59,97]` em 5 sessões e `[23,86–34,85]` em 6 sessões) tem como **hipótese plausível, ainda não isolada por experimento**, a saturação do decodificador H.264 em software (`pc_recv`) somada ao overhead de DTLS-SRTP/RTP dentro do mesmo processo Python (`300–360` fps agregados). Como não houve experimento de isolamento (por exemplo, receptor em processo separado ou receptor somente-RTP sem decodificação H.264), essa atribuição deve ser tratada estritamente como **hipótese**, e não como causa raiz comprovada.

---

## 4. Análise Técnica (Latência de Encode vs Vazão)

1. **Separação latência × vazão comprovada na prática:** Em `libx264` 60 FPS com 4 sessões, o `encode_p95` ainda parecia dentro do orçamento (`12,71 ms <= 16,67 ms`), mas a vazão entregue (`received_fps`) já havia colapsado para **33,10 FPS** (1.075 drops) e a latência de controle/E2E saltado para >4,8 s. Olhar apenas latência de encode mascararia a saturação real do pipeline.
2. **Ganho real de `NVENC` vs `libx264` (cortes indicativos com `n=2`, baixa confiança estatística — recomenda-se `>= 5` repetições em futuras rodadas):**
   - Em **720p30**: nos 2 ensaios executados, `NVENC` manteve **6/6 sessões em 30,00 FPS (`[30,00–30,00]`, 0 drops)** e **41,77% de CPU (`[41,04–42,51%]`)**, cerca de 21,8 pp abaixo de `libx264` (`63,53%`, `[62,08–64,99%]`, com rx variando `[19,54–29,99]` em 6 sessões), consumindo ~436 MiB de 4096 MiB de VRAM (~71 MiB/sessão) e ~991 MB de RAM de processo.
   - Em **720p60**: de forma **indicativa (`n=2`)**, `libx264` sustentou até **3 sessões** estáveis (`[59,99–60,00]` rx FPS, 0 drops), colapsando em 4 sessões (`[32,23–33,98]` rx FPS, `[76,33–78,02%]` CPU); `NVENC` sustentou **3 sessões** perfeitas (`[59,99–60,00]` rx FPS, `[36,59–40,02%]` CPU) e **4 sessões** próximas da meta com dispersão visível (`58,31` mediana, intervalo `[56,67–59,95]` rx FPS, `[1–132]` drops), caindo com ampla variância em 5 sessões (`[36,96–59,97]` rx FPS) e 6 sessões (`[23,86–34,85]` rx FPS), embora mantendo o lado emissor em `59,45 FPS` (`[58,98–59,93]`). Para fixar cortes definitivos em 4–6 sessões, executar nova rodada com **`>= 5` repetições** em janela dedicada.
   - Observação sobre `encode_latency` no `NVENC`: o tempo medido em `enc.encode()` (~7–19 ms P95) inclui conversão `yuv420p -> nv12` em CPU (feita por `HardwareH264._encode_frame` via `frame.reformat(format='nv12')`), upload PCIe e agendamento de executor, enquanto a latência interna do silício NVENC reportada por `nvidia-smi` ficou em **~0,6–2,9 ms**.
3. **Rede (600 Mbps simétricos):** Com entropia realista de gameplay (~4,0–4,15 Mbps/sessão), 6 sessões consomem **~24,5–24,8 Mbps** (~4,1% de 600 Mbps). A rede continua não sendo o primeiro gargalo em 6 sessões.
4. **Limitações honestas do ensaio simulado:**
   - **Causa do colapso de `received_fps` é hipótese não isolada:** `pc_send` e `pc_recv` compartilham o mesmo processo Python; atribuir a queda de `received_fps` em 5–6 sessões @ 60 FPS à saturação do decodificador H.264 em software no `pc_recv` e da pilha DTLS-SRTP/RTP no mesmo processo é uma **hipótese plausível, porém não isolada por experimento** (não foi executado teste de controle com receptor em processo separado nem receptor que apenas contabilize pacotes RTP sem decodificar vídeo).
   - **Medição de envio em loopback (`_send_rtp`):** `sent_fps` e `sent_bitrate_mbps` são medidos no gancho `_send_rtp` do transporte `aiortc` em loopback local, não em interface de rede real; não capturam perdas, jitter, retransmissão ou congestionamento de rede externa.
   - Não inclui captura real de PS5 (Chiaki / Remote Play / HDMI), áudio Opus bidirecional nem jitter de rede pública/5G.
   - **Próximo passo obrigatório antes de liberar 5–6 sessões em produção:** validação em bancada física com consoles PS5 reais autorizada pelo owner.
