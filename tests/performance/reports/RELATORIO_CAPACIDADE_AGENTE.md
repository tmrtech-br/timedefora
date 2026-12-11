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

### 2.1 `libx264` (CPU, `preset=veryfast`, `bitrate=4000 kbps`) — Mediana de 2 repetições (10 s efetivos cada)

| Sessões | Codec Efetivo | FPS Prod / Enc / Sent / Rx | Encode P95 (ms) | Encode P99 (ms) | > 33,33ms (%) | Drops (Med) | Upload Total (Mbps) | CPU Host Méd | RAM Pico (MB) | Loop P95 (ms) |
|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | `libx264` | 30,00 / 30,00 / 30,00 / 30,00 | 4,32 | 5,04 | 0,00% | 0,0 | 4,010 | 13,80% | 241,88 | 1,68 |
| 2 | `libx264` | 30,00 / 30,00 / 30,00 / 30,00 | 7,00 | 7,67 | 0,00% | 0,0 | 8,083 | 25,20% | 271,20 | 1,80 |
| 3 | `libx264` | 30,00 / 30,00 / 30,00 / 30,00 | 9,38 | 10,68 | 0,00% | 0,0 | 12,174 | 33,06% | 298,29 | 1,97 |
| 4 | `libx264` | 30,00 / 30,00 / 30,00 / 30,00 | 12,25 | 13,35 | 0,00% | 0,0 | 16,270 | 43,51% | 329,70 | 2,23 |
| 5 | `libx264` | 30,00 / 30,00 / 30,00 / 30,00 | 14,87 | 16,23 | 0,00% | 0,0 | 20,392 | 53,10% | 364,73 | 3,42 |
| 6 | `libx264` | 29,99 / 29,99 / 29,99 / **24,77*** | 18,48 | 21,04 | 0,00% | 313,5* | 24,508 | 63,53% | 400,60 | 13,90 |

\*Em 6 sessões `libx264` 30 FPS: rep 1 teve `received_fps=19,54` (627 drops em `transport_or_rx`, `e2e_p95=3.877 ms`) enquanto rep 2 manteve `29,99 FPS` com 0 drops — indicando entrada na zona de contenção de CPU/loopback.

### 2.2 `NVENC` (`h264_nvenc` real verificado em 6/6 sessões, 0 fallbacks) — Mediana de 2 repetições

| Sessões | Codec Efetivo (GPU) | FPS Prod / Enc / Sent / Rx | Encode P95 (ms) | Encode P99 (ms) | > 33,33ms (%) | Drops (Med) | Upload Total (Mbps) | CPU Host Méd | RAM Pico (MB) | VRAM Pico (MiB) |
|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | `h264_nvenc` (1/1) | 30,00 / 30,00 / 30,00 / 30,00 | 7,37 | 7,64 | 0,00% | 0,0 | 4,032 | 10,45% | 370,57 | 71 |
| 2 | `h264_nvenc` (2/2) | 30,00 / 30,00 / 30,00 / 30,00 | 9,56 | 10,12 | 0,00% | 0,0 | 8,111 | 20,01% | 492,01 | 153 |
| 3 | `h264_nvenc` (3/3) | 29,95 / 29,95 / 29,95 / 29,95 | 13,37 | 21,20 | 0,23% | 1,5 | 12,159 | 35,31% | 619,35 | 224 |
| 4 | `h264_nvenc` (4/4) | 30,00 / 30,00 / 30,00 / 30,00 | 15,31 | 16,09 | 0,00% | 0,0 | 16,239 | 21,29% | 741,88 | 295 |
| 5 | `h264_nvenc` (5/5) | 30,00 / 30,00 / 30,00 / 30,00 | 16,85 | 19,07 | 0,04% | 0,0 | 20,367 | 28,01% | 868,28 | 366 |
| 6 | `h264_nvenc` (6/6) | **30,00 / 30,00 / 30,00 / 30,00** | 19,07 | 22,12 | 0,00% | **0,0** | 24,608 | **41,77%** | 990,74 | 436 |

---

## 3. Resultados — 720p @ 60 FPS (Orçamento por quadro: 16,67 ms)

### 3.1 `libx264` (CPU, `preset=veryfast`, `bitrate=4000 kbps`) — Mediana de 2 repetições

| Sessões | Codec Efetivo | FPS Prod / Enc / Sent / Rx | Encode P95 (ms) | Encode P99 (ms) | > 16,67ms (%) | Drops (Med) | Upload Total (Mbps) | CPU Host Méd | RAM Pico (MB) | Loop P95 (ms) |
|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | `libx264` | 59,99 / 59,99 / 59,99 / 59,99 | 4,05 | 4,80 | 0,00% | 0,0 | 4,101 | 22,54% | 252,67 | 1,68 |
| 2 | `libx264` | 60,00 / 60,00 / 60,00 / 60,00 | 6,89 | 7,82 | 0,00% | 0,0 | 8,165 | 43,56% | 281,72 | 1,90 |
| 3 | `libx264` | 59,99 / 59,99 / 59,99 / 59,99 | 9,07 | 10,58 | 0,03% | 0,0 | 12,209 | 58,34% | 310,12 | 2,04 |
| 4 | `libx264` | 59,73 / 59,73 / 59,73 / **33,10** | 12,71 | 14,64 | 0,13% | **1.075,0** | 16,185 | 77,17% | 355,33 | 13,41 |
| 5 | `libx264` | 55,99 / 53,28 / 53,28 / **16,91** | 13,61 | 16,54 | 0,51% | **2.154,0** | 18,026 | 79,64% | 392,92 | 17,57 |
| 6 | `libx264` | 42,70 / 41,68 / 41,68 / **11,45** | 16,07 | **20,91** | 3,15% | **2.912,0** | 17,075 | **85,20%** | 417,60 | 25,20 |

### 3.2 `NVENC` (`h264_nvenc` real verificado em 6/6 sessões, 0 fallbacks) — Mediana de 2 repetições

| Sessões | Codec Efetivo (GPU) | FPS Prod / Enc / Sent / Rx | Encode P95 (ms) | Encode P99 (ms) | > 16,67ms (%) | Drops (Med) | Upload Total (Mbps) | CPU Host Méd | RAM Pico (MB) | VRAM Pico (MiB) |
|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | `h264_nvenc` (1/1) | 59,99 / 59,99 / 59,99 / 59,99 | 7,22 | 7,50 | 0,00% | 0,0 | 4,146 | 22,18% | 377,18 | 83 |
| 2 | `h264_nvenc` (2/2) | 60,00 / 60,00 / 60,00 / 60,00 | 9,37 | 9,98 | 0,04% | 0,0 | 8,358 | 29,21% | 497,33 | 153 |
| 3 | `h264_nvenc` (3/3) | 59,99 / 59,99 / 59,99 / 59,99 | 12,39 | 13,22 | 0,00% | 0,0 | 12,530 | 38,30% | 621,26 | 224 |
| 4 | `h264_nvenc` (4/4) | 59,94 / 59,92 / 59,92 / **58,31** | 12,55 | 14,62 | 0,10% | 66,5 | 16,673 | 51,06% | 748,33 | 295 |
| 5 | `h264_nvenc` (5/5) | 59,31 / 59,31 / 59,31 / **48,47*** | 10,21 | 12,26 | 0,01% | 575,5* | 20,619 | 43,80% | 872,12 | 366 |
| 6 | `h264_nvenc` (6/6) | 59,45 / 59,45 / 59,45 / **29,36*** | 8,97 | 11,10 | 0,00% | 1.837,5* | 24,751 | 39,05% | 1.001,83 | 436 |

\*Em 5–6 sessões `NVENC` @ 60 FPS, o lado emissor (`produced`/`encoded`/`sent`) manteve **59,31–59,45 FPS** e `enc_p95` de **8,97–10,21 ms** (0% acima do orçamento de 16,67 ms, `nvidia-smi` confirmando 6 sessões NVENC ativas com ~1,14 ms de latência pura de GPU), mas a recepção em loopback (`received_fps`) caiu por saturação do decodificador H.264 em software (`pc_recv`) e da pilha DTLS-SRTP/RTP dentro do mesmo processo Python (`300–360` fps totais).

---

## 4. Análise Técnica (Latência de Encode vs Vazão)

1. **Separação latência × vazão comprovada na prática:** Em `libx264` 60 FPS com 4 sessões, o `encode_p95` ainda parecia dentro do orçamento (`12,71 ms <= 16,67 ms`), mas a vazão entregue (`received_fps`) já havia colapsado para **33,10 FPS** (1.075 drops) e a latência de controle/E2E saltado para >4,8 s. Olhar apenas latência de encode mascararia a saturação real do pipeline.
2. **Ganho real de `NVENC` vs `libx264`:**
   - Em **720p30**: `NVENC` sustentou **6/6 sessões em 30,00 FPS com 0 drops** e **41,8% de CPU** (21,7 pp abaixo dos 63,5% do `libx264`), consumindo apenas ~436 MiB de 4096 MiB de VRAM (~71 MiB/sessão) e ~991 MB de RAM de processo.
   - Em **720p60**: `libx264` sustenta até **3 sessões** estáveis (colapsando em 4 sessões com 77% CPU); `NVENC` sustenta **3 sessões** perfeitas (38% CPU) e **4 sessões** quase cheias (`58,31` rx FPS mediana; rep 2: `59,95 FPS`, 1 drop, 51% CPU), mantendo o emissor em `59,45 FPS` mesmo em 6 sessões.
   - Observação sobre `encode_latency` no `NVENC`: o tempo medido em `enc.encode()` (~7–19 ms P95) inclui conversão `yuv420p -> nv12` em CPU (feita por `HardwareH264._encode_frame` via `frame.reformat(format='nv12')`), upload PCIe e agendamento de executor, enquanto a latência interna do silício NVENC reportada por `nvidia-smi` ficou em **~0,6–2,9 ms**.
3. **Rede (600 Mbps simétricos):** Com entropia realista de gameplay (~4,0–4,15 Mbps/sessão), 6 sessões consomem **~24,5–24,8 Mbps** (~4,1% de 600 Mbps). A rede continua não sendo o primeiro gargalo em 6 sessões.
4. **Limitações honestas do ensaio simulado:**
   - `pc_send` e `pc_recv` compartilham o mesmo processo Python (decodificação H.264 em software no `pc_recv` disputa CPU/event-loop em 5–6 sessões @ 60 FPS).
   - Não inclui captura real de PS5 (Chiaki / Remote Play / HDMI), áudio Opus bidirecional nem jitter de rede pública/5G.
   - **Próximo passo obrigatório antes de liberar 5–6 sessões em produção:** validação em bancada física com consoles PS5 reais autorizada pelo owner.
