# Relatório Consolidado — QA Streaming Lab (Card #273)

**Data/Hora (UTC):** 2026-12-12T01:12:02Z  
**Status do Baseline:** **PENDENTE DE REGENERAÇÃO EM HOST OCIOSO** (gerado **antes da implementação do guard R1**; regeneração aguardando janela autorizada pelo owner)  
**Host de QA:** Windows 11 | CPU 8 núcleos lógicos | RAM 15.84 GiB | GPU NVIDIA GeForce GTX 1650, 621.47  
**Stack real:** `aiortc` 1.17.0 + `PyAV` 19.0.2 + `consoleagent.video_encoder` + `consoleagent.media_telemetry` (`libvmaf`: disponível)  
**Reutilização:** helpers de `tests/performance/helpers/{safety,metrics,sys_monitor,charts}.py` + código de produto apenas em leitura (`agent/consoleagent/{video_encoder,media_telemetry,input_timing}.py`); sem merge da branch `orca/qa-264-fps-bench` para manter diff limpo e livre de conflitos.

> **AVISO OBRIGATÓRIO — Escopo de Loopback Isolado vs Hardware Físico:**  
> Validado exclusivamente em loopback local isolado aiortc (RTCConfiguration(iceServers=[]), sem STUN/TURN externo, sem rede de clientes, sem PS5 físico e sem capturadora HDMI). Latência medida refere-se ao pipeline de encode/loopback/impedância simulada em QA e NÃO substitui nem equivale a input-to-photon real em hardware físico.

> **STATUS DO BASELINE — Pré-Guard R1 / Regeneração PENDENTE:**  
> Este baseline ([streaming_lab_baseline.json](streaming_lab_baseline.json) e gráficos SVG) foi gerado **antes da implementação do guard R1** (`assert_host_ready_for_streaming_lab`) e da captura de exceção R2 (`nvenc_fallback_errors`), portanto não contém `preload_host_guard` nem evidência de exceção do encoder em runtime. A **regeneração em host ocioso está PENDENTE (aguardando janela autorizada pelo owner)** — não foi reexecutada agora porque há `ConsoleAgent` de produção ativo no host (o próprio guard R1 bloqueia a execução), e nenhum dado foi simulado.

## Artefatos Gerados
- Baseline consolidado JSON: [streaming_lab_baseline.json](streaming_lab_baseline.json)
- Relatórios detalhados por cenário/sessão: `tests/performance/reports/streaming_lab_sessions/*.json`
- Gráficos SVG: [streaming_lab_quality.svg](streaming_lab_quality.svg) | [streaming_lab_latency.svg](streaming_lab_latency.svg) | [streaming_lab_fps.svg](streaming_lab_fps.svg)

## 1. Verificação Real de Encoder (`h264_nvenc` vs `consoleagent/video_encoder.py`)
- **Probe direto do hardware `h264_nvenc`:** `available=True`, `supports_720p60=True`, `supports_1080p60_level42=True`.
- **Achado no código de produto (somente leitura, sem alteração) e hipótese provável para fallback em 1080p60:** em `agent/consoleagent/video_encoder.py:123-131`, `HardwareH264._open_hardware` fixa `level='3.2'` para `fps > 30` no NVENC sem considerar resolução (`_encode_frame`, linhas 141-151, captura `av.FFmpegError`/`ValueError` e ativa fallback silencioso para `libx264`). Como nenhuma exceção/mensagem de erro do encoder foi capturada em runtime no JSON desta execução, a causa exata do fallback em **1080p60** (ex.: rejeição de `level='3.2'` com `ArgumentError` pelo driver NVENC, já que 1080p60 exige nível H.264 >= 4.2) é tratada explicitamente como **hipótese/inferência provável**, sustentada pela correlação medida resolução x fallback (fallback em 1/3/5 sessões 1080p60 vs nenhum fallback em 720p60, enquanto o probe direto confirma `supports_1080p60_level42=True`) e pela leitura de `video_encoder.py:123-131`. Observação adicional (somente leitura, sem alteração de produto): `video_encoder.py:132-135` também fixa `level='32'` para backends QSV/AMF quando `fps > 30`, com potencial limitação equivalente em 1080p60 (não testado neste host). O laboratório registra o fallback explicitamente em `nvenc_fallback_detected=True` (e grava `nvenc_fallback_error` quando a exceção é capturada em runtime) e **reprova** o gate em vez de mascarar.

## 2. Matriz em Rede Estável (Loopback Isolado QA — 1, 3 e 5 Sessões)

| Cenário | Encoder (Req -> Efetivo) | FPS Prod/Enc/Sent/Rx | Encode P50/P95/P99 (ms) | E2E Loopback P95 (ms) | Controle P95 (ms) | PSNR-Y (dB) | SSIM-Y | VMAF | Freezes >500ms | Perda (%) | CPU/RAM/GPU Méd (%) | Gate |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `720p30_nvenc_1s_stable` | `nvenc` -> `h264_nvenc` | 29.9 / 29.9 / 29.9 / 29.9 | 2.93 / 3.23 / 4.46 | 10.16 | 1.04 | 32.86 | 0.8590 | 95.0 | 0 | 0.00 | 6.2 / 63.9 / 1.0 | **PASS** |
| `720p30_nvenc_3s_stable` | `nvenc` -> `h264_nvenc` | 30.0 / 30.0 / 30.0 / 30.0 | 4.32 / 9.16 / 11.83 | 21.54 | 3.99 | 32.81 | 0.8550 | 94.5 | 0 | 0.00 | 18.5 / 65.4 / 3.1 | **PASS** |
| `720p30_nvenc_5s_stable` | `nvenc` -> `h264_nvenc` | 30.0 / 30.0 / 30.0 / 30.0 | 3.17 / 8.02 / 9.62 | 26.72 | 6.48 | 32.69 | 0.8520 | 96.8 | 0 | 0.00 | 17.9 / 67.3 / 4.7 | **FAIL** |
| `720p60_nvenc_1s_stable` | `nvenc` -> `h264_nvenc` | 59.9 / 59.9 / 59.9 / 60.1 | 2.79 / 3.08 / 3.76 | 8.95 | 1.03 | 31.11 | 0.7990 | 83.7 | 0 | 0.00 | 16.6 / 63.5 / 1.1 | **FAIL** |
| `720p60_nvenc_3s_stable` | `nvenc` -> `h264_nvenc` | 60.1 / 59.9 / 59.9 / 60.1 | 3.60 / 6.26 / 10.29 | 24.94 | 4.29 | 31.41 | 0.8110 | 89.9 | 0 | 0.00 | 21.6 / 65.7 / 5.3 | **FAIL** |
| `720p60_nvenc_5s_stable` | `nvenc` -> `h264_nvenc` | 46.8 / 46.0 / 46.0 / 30.2 | 4.07 / 8.70 / 113.54 | 2126.75 | 1080.11 | 29.73 | 0.7470 | 77.0 | 0 | 0.00 | 26.4 / 66.7 / 8.4 | **FAIL** |
| `1080p60_nvenc_1s_stable` | `nvenc` -> `libx264` **(FALLBACK)** | 59.9 / 60.1 / 60.1 / 59.9 | 8.59 / 13.61 / 16.09 | 31.47 | 3.73 | 29.94 | 0.7120 | 77.9 | 0 | 0.00 | 30.6 / 64.0 / 0.0 | **FAIL** |
| `1080p60_nvenc_3s_stable` | `nvenc` -> `libx264` **(FALLBACK)** | 58.4 / 47.0 / 47.0 / 10.6 | 11.18 / 20.40 / 25.33 | 5887.86 | 2734.15 | 28.03 | 0.6710 | 51.9 | 0 | 0.00 | 54.3 / 64.5 / 0.0 | **FAIL** |
| `1080p60_nvenc_5s_stable` | `nvenc` -> `libx264` **(FALLBACK)** | 48.6 / 30.9 / 30.9 / 3.6 | 16.43 / 21.69 / 28.37 | 7632.51 | N/A | 30.28 | 0.7490 | 47.9 | 0 | 0.00 | 42.4 / 65.1 / 0.0 | **FAIL** |
| `720p30_libx264_1s_stable` | `libx264` -> `libx264` | 30.0 / 30.0 / 30.0 / 30.0 | 4.78 / 5.71 / 6.37 | 11.26 | 1.29 | 32.22 | 0.8470 | 88.1 | 0 | 0.00 | 25.8 / 63.6 / 0.0 | **FAIL** |
| `720p60_libx264_1s_stable` | `libx264` -> `libx264` | 59.9 / 60.1 / 60.1 / 59.9 | 4.41 / 5.76 / 6.98 | 11.36 | 1.08 | 30.45 | 0.7800 | 75.0 | 0 | 0.00 | 25.3 / 63.8 / 0.0 | **FAIL** |
| `720p60_libx264_5s_stable` | `libx264` -> `libx264` | 59.9 / 53.8 / 53.8 / 24.4 | 5.41 / 10.60 / 15.46 | 5622.89 | 2872.66 | 23.11 | 0.5560 | 46.1 | 0 | 0.00 | 48.4 / 64.4 / 0.0 | **FAIL** |
| `1080p60_libx264_1s_stable` | `libx264` -> `libx264` | 60.1 / 60.0 / 60.0 / 60.0 | 8.65 / 12.68 / 15.40 | 29.08 | 2.33 | 29.67 | 0.7040 | 73.9 | 0 | 0.00 | 37.6 / 63.9 / 0.0 | **FAIL** |

### Falhas / Gargalos Reais Observados na Rede Estável
- **`720p30_nvenc_5s_stable`:** control_p95_ms: observed=6.48 vs limit=< 5.0
- **`720p60_nvenc_1s_stable`:** ssim_y_mean: observed=0.799 vs limit=>= 0.85
- **`720p60_nvenc_3s_stable`:** ssim_y_mean: observed=0.811 vs limit=>= 0.85
- **`720p60_nvenc_5s_stable`:** control_p95_ms: observed=1080.11 vs limit=< 5.0; fps_received_mean: observed=30.168 vs limit=>= 54.0; ssim_y_mean: observed=0.747 vs limit=>= 0.85
- **`1080p60_nvenc_1s_stable`:** nvenc_no_silent_fallback: observed=1 vs limit=0 (h264_nvenc solicitado mas caiu em fallback libx264); nvenc_encode_p95_ms_60fps: observed=13.61 vs limit=< 12.0; ssim_y_mean: observed=0.712 vs limit=>= 0.85
- **`1080p60_nvenc_3s_stable`:** nvenc_no_silent_fallback: observed=3 vs limit=0 (h264_nvenc solicitado mas caiu em fallback libx264); nvenc_encode_p95_ms_60fps: observed=20.4 vs limit=< 12.0; control_p95_ms: observed=2734.15 vs limit=< 5.0; fps_received_mean: observed=10.627 vs limit=>= 54.0; ssim_y_mean: observed=0.671 vs limit=>= 0.85
- **`1080p60_nvenc_5s_stable`:** nvenc_no_silent_fallback: observed=5 vs limit=0 (h264_nvenc solicitado mas caiu em fallback libx264); nvenc_encode_p95_ms_60fps: observed=21.69 vs limit=< 12.0; fps_received_mean: observed=3.606 vs limit=>= 54.0; ssim_y_mean: observed=0.749 vs limit=>= 0.85
- **`720p30_libx264_1s_stable`:** ssim_y_mean: observed=0.847 vs limit=>= 0.85
- **`720p60_libx264_1s_stable`:** ssim_y_mean: observed=0.78 vs limit=>= 0.85
- **`720p60_libx264_5s_stable`:** control_p95_ms: observed=2872.66 vs limit=< 5.0; fps_received_mean: observed=24.394 vs limit=>= 54.0; psnr_y_mean_db: observed=23.109 vs limit=>= 28.0; ssim_y_mean: observed=0.556 vs limit=>= 0.85
- **`1080p60_libx264_1s_stable`:** ssim_y_mean: observed=0.704 vs limit=>= 0.85

## 3. Cenários com Simulação Isolada de Rede em QA (Perda, Jitter, RTT e Banda Variável)

Separação explícita entre **qualidade da origem** (PSNR ideal 100 dB / SSIM 1,0 + baseline limpo), **perda adicional do pipeline/rede** (`ΔPSNR`, `ΔSSIM`, `ΔVMAF`) e **RTT de rede vs latência local de encode/pipeline**.

| Cenário | Perfil de Rede QA | FPS Rx | Encode P95 (ms) | RTT Adic / RTCP (ms) | E2E Total P95 (ms) | Local excl. Rede P95 (ms) | PSNR-Y (dB) / Δ vs Limpo | SSIM-Y / Δ | VMAF / Δ | Freezes >500ms | Perda Efetiva (%) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `720p60_nvenc_1s_loss_jitter` | loss=2.0%, jitter=12.0ms, RTT+40.0ms | 60.2 | 3.36 | 40 / 31.4 | 73.08 | 53.05 | 31.41 / +0.31 | 0.8110 / +0.0120 | 83.6 / -0.1 | 0 | 2.04 |
| `720p60_nvenc_1s_variable_bw` | loss=1.0%, jitter=8.0ms, RTT+30.0ms, bw=6000->1800->5000kbps | 14.4 | 3.30 | 30 / 35.8 | 1284.78 | 1144.54 | 31.59 / +0.48 | 0.8220 / +0.0230 | 67.6 / -16.1 | 1 | 64.52 |
| `720p60_nvenc_3s_loss_jitter` | loss=2.0%, jitter=12.0ms, RTT+40.0ms | 49.4 | 5.59 | 40 / 94.2 | 864.31 | 844.16 | 29.92 / -1.19 | 0.7830 / -0.0160 | 82.1 / -1.5 | 7 | 2.24 |

## 4. Resumo por Sessão (Detalhamento Individual)

| Cenário | Sessão | Encoder Efetivo | FPS Rx | Alinhamento (%) | Encode P95 (ms) | E2E P95 (ms) | Pacing P95 (ms) | PSNR-Y (dB) | SSIM-Y | VMAF | Freezes | Fila Máx |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `720p30_nvenc_1s_stable` | #1 | `h264_nvenc` | 29.9 | 100.0 | 3.23 | 10.16 | 35.28 | 32.86 | 0.8590 | 95.0 | 0 | 0 |
| `720p30_nvenc_3s_stable` | #1 | `h264_nvenc` | 30.0 | 100.0 | 7.91 | 21.54 | 39.70 | 32.84 | 0.8570 | 94.5 | 0 | 0 |
| `720p30_nvenc_3s_stable` | #2 | `h264_nvenc` | 30.0 | 100.0 | 7.09 | 20.47 | 37.99 | 32.79 | 0.8550 | 94.6 | 0 | 0 |
| `720p30_nvenc_3s_stable` | #3 | `h264_nvenc` | 30.0 | 100.0 | 9.16 | 19.97 | 38.37 | 32.79 | 0.8540 | 94.4 | 0 | 0 |
| `720p30_nvenc_5s_stable` | #1 | `h264_nvenc` | 30.0 | 100.0 | 5.30 | 25.83 | 45.08 | 32.65 | 0.8510 | 97.2 | 0 | 0 |
| `720p30_nvenc_5s_stable` | #2 | `h264_nvenc` | 30.0 | 100.0 | 5.31 | 26.44 | 42.03 | 32.90 | 0.8580 | 95.6 | 0 | 0 |
| `720p30_nvenc_5s_stable` | #3 | `h264_nvenc` | 30.0 | 100.0 | 4.47 | 25.63 | 45.21 | 32.61 | 0.8500 | 97.0 | 0 | 0 |
| `720p30_nvenc_5s_stable` | #4 | `h264_nvenc` | 30.0 | 100.0 | 7.08 | 26.72 | 44.92 | 32.64 | 0.8510 | 97.0 | 0 | 0 |
| `720p30_nvenc_5s_stable` | #5 | `h264_nvenc` | 30.0 | 100.0 | 8.02 | 26.32 | 43.30 | 32.64 | 0.8510 | 97.2 | 0 | 0 |
| `720p60_nvenc_1s_stable` | #1 | `h264_nvenc` | 60.1 | 100.0 | 3.08 | 8.95 | 18.71 | 31.11 | 0.7990 | 83.7 | 0 | 0 |
| `720p60_nvenc_3s_stable` | #1 | `h264_nvenc` | 60.1 | 100.0 | 5.77 | 22.81 | 22.50 | 31.38 | 0.8100 | 89.9 | 0 | 0 |
| `720p60_nvenc_3s_stable` | #2 | `h264_nvenc` | 60.1 | 100.0 | 5.85 | 24.94 | 20.79 | 31.43 | 0.8110 | 89.8 | 0 | 0 |
| `720p60_nvenc_3s_stable` | #3 | `h264_nvenc` | 60.1 | 100.0 | 6.26 | 24.71 | 21.93 | 31.40 | 0.8110 | 90.0 | 0 | 0 |
| `720p60_nvenc_5s_stable` | #1 | `h264_nvenc` | 29.0 | 100.0 | 7.73 | 1796.65 | 93.73 | 29.93 | 0.7580 | 79.4 | 0 | 2 |
| `720p60_nvenc_5s_stable` | #2 | `h264_nvenc` | 32.1 | 100.0 | 7.29 | 1528.05 | 67.20 | 29.01 | 0.7230 | 74.7 | 0 | 2 |
| `720p60_nvenc_5s_stable` | #3 | `h264_nvenc` | 26.1 | 100.0 | 8.70 | 2126.75 | 125.67 | 31.46 | 0.8080 | 83.4 | 0 | 2 |
| `720p60_nvenc_5s_stable` | #4 | `h264_nvenc` | 31.5 | 100.0 | 8.23 | 1554.08 | 59.91 | 29.02 | 0.7200 | 74.3 | 0 | 2 |
| `720p60_nvenc_5s_stable` | #5 | `h264_nvenc` | 32.2 | 100.0 | 7.97 | 1451.68 | 68.31 | 29.20 | 0.7260 | 73.2 | 0 | 2 |
| `1080p60_nvenc_1s_stable` | #1 | `libx264` | 59.9 | 100.0 | 13.61 | 31.47 | 22.93 | 29.94 | 0.7120 | 77.9 | 0 | 0 |
| `1080p60_nvenc_3s_stable` | #1 | `libx264` | 8.7 | 100.0 | 17.66 | 5887.86 | 185.64 | 29.61 | 0.7130 | 60.0 | 0 | 2 |
| `1080p60_nvenc_3s_stable` | #2 | `libx264` | 8.4 | 100.0 | 20.40 | 5872.53 | 191.40 | 29.89 | 0.7160 | 62.7 | 0 | 2 |
| `1080p60_nvenc_3s_stable` | #3 | `libx264` | 14.8 | 87.8 | 17.76 | 5354.10 | 139.05 | 24.58 | 0.5850 | 33.0 | 0 | 2 |
| `1080p60_nvenc_5s_stable` | #1 | `libx264` | 3.6 | 100.0 | 21.48 | 7552.12 | 379.14 | 29.98 | 0.7240 | 42.4 | 0 | 2 |
| `1080p60_nvenc_5s_stable` | #2 | `libx264` | 3.6 | 100.0 | 21.28 | 7632.51 | 386.22 | 30.23 | 0.7520 | 51.9 | 0 | 2 |
| `1080p60_nvenc_5s_stable` | #3 | `libx264` | 3.6 | 100.0 | 21.64 | 7552.97 | 425.19 | 30.18 | 0.7620 | 52.3 | 0 | 2 |
| `1080p60_nvenc_5s_stable` | #4 | `libx264` | 3.6 | 100.0 | 21.69 | 7478.40 | 434.68 | 29.93 | 0.7380 | 47.9 | 0 | 2 |
| `1080p60_nvenc_5s_stable` | #5 | `libx264` | 3.5 | 100.0 | 21.67 | 7557.54 | 429.58 | 31.09 | 0.7690 | 45.0 | 0 | 2 |
| `720p30_libx264_1s_stable` | #1 | `libx264` | 30.0 | 100.0 | 5.71 | 11.26 | 35.48 | 32.22 | 0.8470 | 88.1 | 0 | 0 |
| `720p60_libx264_1s_stable` | #1 | `libx264` | 59.9 | 100.0 | 5.76 | 11.36 | 19.20 | 30.45 | 0.7800 | 75.0 | 0 | 0 |
| `720p60_libx264_5s_stable` | #1 | `libx264` | 29.0 | 100.0 | 9.67 | 4510.90 | 87.32 | 21.88 | 0.5170 | 44.2 | 0 | 2 |
| `720p60_libx264_5s_stable` | #2 | `libx264` | 25.0 | 98.2 | 10.40 | 4876.65 | 104.53 | 22.74 | 0.5470 | 44.8 | 0 | 2 |
| `720p60_libx264_5s_stable` | #3 | `libx264` | 22.1 | 100.0 | 10.60 | 5262.11 | 113.83 | 24.05 | 0.5740 | 47.4 | 0 | 2 |
| `720p60_libx264_5s_stable` | #4 | `libx264` | 27.4 | 100.0 | 10.13 | 4693.46 | 90.53 | 21.93 | 0.5210 | 42.5 | 0 | 2 |
| `720p60_libx264_5s_stable` | #5 | `libx264` | 18.4 | 98.4 | 10.12 | 5622.89 | 113.57 | 24.94 | 0.6200 | 51.6 | 0 | 2 |
| `1080p60_libx264_1s_stable` | #1 | `libx264` | 60.0 | 100.0 | 12.68 | 29.08 | 21.62 | 29.67 | 0.7040 | 73.9 | 0 | 0 |
| `720p60_nvenc_1s_loss_jitter` | #1 | `h264_nvenc` | 60.2 | 100.0 | 3.36 | 73.08 | 49.52 | 31.41 | 0.8110 | 83.6 | 0 | 0 |
| `720p60_nvenc_1s_variable_bw` | #1 | `h264_nvenc` | 14.4 | 36.5 | 3.30 | 1284.78 | 234.04 | 31.59 | 0.8220 | 67.6 | 1 | 0 |
| `720p60_nvenc_3s_loss_jitter` | #1 | `h264_nvenc` | 49.5 | 88.3 | 5.26 | 780.51 | 71.41 | 29.83 | 0.7770 | 81.8 | 3 | 0 |
| `720p60_nvenc_3s_loss_jitter` | #2 | `h264_nvenc` | 50.7 | 97.7 | 5.59 | 772.04 | 76.77 | 28.68 | 0.7660 | 77.8 | 1 | 0 |
| `720p60_nvenc_3s_loss_jitter` | #3 | `h264_nvenc` | 48.0 | 95.2 | 5.36 | 864.31 | 80.64 | 31.25 | 0.8050 | 86.8 | 3 | 0 |

## 5. Cenários Dependentes de Hardware Físico / Bancada PS5 (NÃO Aprovados por Mock)

| ID | Cenário | Status | Aprovado por Mock? | Motivo |
|---|---|---|---|---|
| `PS5-PHY-001` | Captura real PS5 físico (Chiaki/Remote Play/HDMI) em 720p30, 720p60 e 1080p60 | **BLOQUEADO - aguarda hardware autorizado** | Não | Depende de console PS5 físico, captura HDMI e autorização expressa do owner. |
| `PS5-PHY-002` | Latência input-to-photon ponta a ponta (controle -> WebRTC -> ConsoleAgent -> PS5 -> display) | **BLOQUEADO - aguarda hardware autorizado** | Não | RTT e loopback local medem apenas encode/transporte de QA; input-to-photon exige medição física com hardware. |
| `PS5-PHY-003` | Streaming em rede real de clientes (Wi-Fi/4G/5G/NAT/TURN/ISP real) | **BLOQUEADO - aguarda hardware autorizado** | Não | Proibido usar rede de clientes em QA automatizado; simulador QA substitui apenas testes isolados em loopback. |
| `PS5-PHY-004` | 5 consoles PS5 simultâneos em bancada física (HDMI, energia, térmica, rede LAN real) | **BLOQUEADO - aguarda hardware autorizado** | Não | Loopback com 5 sessões valida apenas capacidade de software/GPU do host de QA, nunca bancada física completa. |

## 6. Critérios de Regressão Utilizados (Rede Estável)
- Zero freezes > 500 ms (`freezes_gt_500ms == 0`)
- Latência de controle DataChannel P95 < 5,0 ms
- Latência de encode NVENC @ 60 FPS P95 < 12,0 ms (e < orçamento por quadro nos demais perfis)
- Perda de pacotes < 0,5%
- Recursos críticos sustentados (CPU, RAM, GPU) < 80%
- Qualidade visual mínima: PSNR-Y >= 28,0 dB, SSIM-Y >= 0,85, alinhamento temporal >= 90%
- Proibido fallback silencioso de `h264_nvenc` para `libx264`

## 7. Como Reproduzir
```powershell
$env:PERF_QA_OPT_IN="1"
$env:PERF_STREAMING_LAB_MAX_SESSIONS="5"
$env:PYTHONPATH="tests/performance"
E:\LocadoraOnline\_envs\agent-win313\Scripts\python.exe -m streaming_lab --baseline
```
