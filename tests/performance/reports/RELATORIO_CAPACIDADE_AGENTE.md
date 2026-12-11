# Relatório de Capacidade Simulada do Agente e Streaming PS5

**Alvo:** `ConsoleAgent` (`agent/consoleagent/video_encoder.py` + `aiortc` 1.16.0 + `PyAV` 18.1.1 + `asyncio`)  
**Hardware do teste:** CPU 8 núcleos lógicos, 16 GiB RAM, GPU NVIDIA GeForce GTX 1650 (4096 MiB VRAM)  
**Commit:** `0eb32f3`  
**Comando:** `python tests/performance/agent/test_agent_capacity_sim.py --max-sessions 6 --duration 6 --fps 30`  
**Gráficos:** [agent_fps.svg](file:///E:/LocadoraOnline/_worktrees/AGY-QA-PERFORMANCE/tests/performance/reports/agent_fps.svg) | [agent_encode_p95.svg](file:///E:/LocadoraOnline/_worktrees/AGY-QA-PERFORMANCE/tests/performance/reports/agent_encode_p95.svg)

> **Aviso obrigatório:** Este ensaio utilizou **sessões simuladas** (quadros sintéticos 1280×720 @ 30 FPS em loopback `aiortc` com `libx264`, sem PS5 físico, sem Chiaki e sem capturadora HDMI). **Não comprova capacidade real de 6 PS5 físicos em produção.**

## 1. Resultados por Quantidade de Sessões (1 a 6)

| Sessões | Codec | FPS Médio (meta 30) | Encode P95 (ms) | Quadros > 33,3ms | CPU Host Méd | RAM Processo Pico | Event Loop P95 (ms) | Upload Simulado (Mbps) | % de 600 Mbps |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | `libx264` | 54,33 | 5,32 | 3 | 38,35% | 75,44 MB | 15,08 | 0,051 | 0,01% |
| 2 | `libx264` | 49,59 | 11,04 | 2 | 46,45% | 310,21 MB | 15,75 | 0,095 | 0,02% |
| 3 | `libx264` | 52,17 | 16,28 | 1 | 38,75% | 610,16 MB | 15,11 | 0,149 | 0,02% |
| 4 | `libx264` | 49,33 | 20,12 | 9 | 36,93% | 1.320,62 MB | 15,05 | 0,189 | 0,03% |
| 5 | `libx264` | 47,80 | 28,56 | 32 | 39,52% | 1.682,10 MB | 15,09 | 0,230 | 0,04% |
| 6 | `libx264` | 41,86 | **32,85** | **62** | 51,53% | **2.784,17 MB** | 14,93 | 0,242 | 0,04% |

## 2. Análise Técnica

1. **Saturação de codificação em CPU (`libx264`):** O tempo de encode P95 cresce linearmente (~5,4 ms por sessão adicional), atingindo **32,85 ms** em 6 sessões — praticamente no teto do orçamento de 33,3 ms para 30 FPS (e muito acima de 16,6 ms para 60 FPS), com 62 quadros estourando o orçamento mesmo em imagem estática sintética.
2. **Consumo de RAM:** Sobe de 75,4 MB (1 sessão) para **2.784,2 MB** (6 sessões) devido aos buffers de `PyAV`/`aiortc` por sessão.
3. **Event loop `asyncio`:** Manteve-se estável (~15 ms P95) porque `enc.encode` roda em executor (`run_in_executor`), sem bloquear o loop principal.
4. **Rede (600 Mbps simétricos):** Em cenários reais (4–8 Mbps por stream H.264), 6 sessões consumiriam ~24–48 Mbps (~4%–8% de 600 Mbps nominais), não sendo a rede o primeiro gargalo em 6 sessões, e sim **CPU/encoder** e **RAM**.
5. **Próximo passo (bancada física):** Solicitar autorização ao Thiago para validar 1–6 PS5 físicos com `NVENC` (GTX 1650) e captura real, pois `libx264` em CPU não terá folga para 6 sessões reais em 60 FPS.
