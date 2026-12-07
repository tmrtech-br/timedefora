# MEL-0078 — medição H.264 offline

05/12/2026; branch `fase5/codex-MEL-0078-bench`, base `835b8c4`. Somente bancada/documentação; agente e `config.json` intactos. Sem console, rede ou capturas reais.

## Reprodução e método

```powershell
& E:/LocadoraOnline/_envs/agent-win313/Scripts/python.exe tools/bench_h264_offline.py --frames 60 --repeats 2 --output output/mel0078.json
# Retomar casos ausentes: mesmo comando com --resume.
```

Ambiente existente: Python 3.13.5, PyAV 19.0.2, numpy 2.5.5, aiortc 1.17.0, Windows 11 x64. Em outra máquina, usar seu Python com essas dependências. [Dados completos](MEL-0078-bench-offline.json): 72 casos (36 combinações × 2), CPU/bibliotecas e hashes do encoder/fonte. Tempos locais não representam o host das partidas.

Cena determinística cinza: grades de 3 pixels, linhas finas, diagonais, pan e objeto móvel; 60 quadros/2 segundos a 30 FPS. Fonte ideal 900p → bilinear 720p → primeira compressão H.264 medium/6 Mbps sem VBV → decode. **6 Mbps é somente a fonte sintética fixa**, não a mudança rejeitada pelo dono. Mede a segunda compressão; não representa todos os jogos/cortes/cor.

Usa diretamente `PresetH264._open` (`agent/consoleagent/video_encoder.py:48`): libx264, YUV420p, Baseline 3.1, zerolatency, threads/GOP padrão, primeiro quadro I. VBV on: maxrate=alvo, bufsize=alvo/2. Alvos fixos 3,5/4/4,5 Mbps isolam o encoder; no agente inicia em 2,5 Mbps (`SessionBitrate`, linha 18) e varia com REMB. Não simula RTP, perdas, resets ou pedidos de keyframe.

**Pós:** encode 720p → bilinear 900p. **Pré:** bilinear 900p → encode. Referência comum: fonte 720p decodificada ampliada bilinear para 900p. PSNR/SSIM de luminância, média por quadro; SSIM local 8×8 não sobreposto, variância populacional, C1=6,5025/C2=58,5225; últimas 4 linhas descartadas somente no SSIM 900p. Não equivale ao SSIM gaussiano. JSON inclui métricas nativas 720p no caminho pós.

Bilinear PyAV aproxima o navegador, sem medir seu renderizador/DPR/GPU. Pré é contrafactual: `webrtc.make_video_track._grab` (`agent/consoleagent/webrtc.py:150`) só reduz fontes maiores. **900p excede os macroblocos do nível 3.1 anunciado**; gerar esse bitstream não valida WebRTC. Não é proposta de habilitar 900p.

Tempo: somente `context.encode(frame)`, incluindo primeiro I; exclui abertura, escala, métricas e decode (flush separado no JSON). Aquecimento de 5 quadros, segunda rodada em ordem inversa. Tabelas: médias entre rodadas, inclusive dos p95; não são latência ponta a ponta nem capacidade simultânea.

## Resultados

Alvo 4000 kbps; métricas visuais na mesma tela 1600×900:

| Preset | VBV | Escala | kbps real | PSNR 900p (dB) | SSIM 900p | Encode médio / p95 (ms) |
|---|---|---|---:|---:|---:|---:|
| veryfast | off | pós | 4141 | 33.52 | 0.9366 | 5.99 / 7.11 |
| veryfast | off | pré | 3732 | 32.57 | 0.8953 | 7.62 / 8.86 |
| veryfast | on | pós | 3985 | 33.25 | 0.9288 | 6.93 / 9.84 |
| veryfast | on | pré | 3656 | 32.61 | 0.8968 | 7.49 / 8.81 |
| fast | off | pós | 3968 | 35.04 | 0.9508 | 14.25 / 18.16 |
| fast | off | pré | 3688 | 32.41 | 0.8901 | 18.03 / 22.44 |
| fast | on | pós | 3734 | 34.52 | 0.9410 | 15.98 / 20.54 |
| fast | on | pré | 3604 | 32.40 | 0.8899 | 17.46 / 23.01 |
| medium | off | pós | 3953 | 35.20 | 0.9521 | 15.87 / 20.50 |
| medium | off | pré | 3693 | 32.42 | 0.8906 | 18.05 / 24.16 |
| medium | on | pós | 3732 | 34.61 | 0.9417 | 16.84 / 22.28 |
| medium | on | pré | 3597 | 32.40 | 0.8898 | 19.30 / 24.79 |

Sensibilidade ao alvo, medium/VBV off/escala pós:

| Alvo (kbps) | Real (kbps) | PSNR / SSIM 900p | Encode médio / p95 (ms) |
|---:|---:|---:|---:|
| 3500 | 3452 | 34.25 / 0.9401 | 16.65 / 21.37 |
| 4000 | 3953 | 35.20 / 0.9521 | 15.87 / 20.50 |
| 4500 | 4457 | 36.38 / 0.9646 | 18.49 / 23.79 |

## Recomendação e confirmação do dono

Manter fonte/encode 720p e ampliar na exibição. A 4 Mbps sem VBV, medium/pós ganhou **1,67 dB e 0,0155 SSIM** sobre veryfast/pós, com encode médio **15,87 vs 5,99 ms**. Fast ficou próximo (35,04 vs 35,20 dB): alternativa já suportada para A/B se medium pesar. Não prova ganho perceptível em jogo real ou CPU suficiente no servidor.

Medium/VBV off superou on em **0,59 dB e 0,0104 SSIM**, mas entregou mais bits (3953 vs 3732 kbps). Não atribuir tudo à eficiência nem concluir segurança de rede: a média não caracteriza rajadas. Manter o roteiro atual off para avaliação do dono, sem alterar configuração aqui. 4,5 Mbps ganhou nesta cena, mas não justifica aumento automático sem REMB/rede/teto efetivo permitirem.

Ampliar antes perdeu **2,78 dB e 0,0615 SSIM** em medium/4 Mbps/VBV off, além do custo de escala fora dos tempos. Não cria detalhe. Não proponho chave nova: não apareceu ganho seguro que a justifique. Não reabrir 720p high, 1080p, NVENC ou 6000 kbps com esta bancada.

**Só o dono confirma:** nitidez em movimento/textos nos jogos reais; detalhe perdido na origem; codec/target/REMB efetivos; p95 de encode e folga para todas as sessões no host; latência de controle, rajadas, perda, jitter e travadas; escala/compositor/DPR em janela e fullscreen, inclusive Safari/iPhone. Comparar uma variável por vez, mesmo trecho/cliente/rede; prazo de 33,3 ms a 30 FPS inclui mais que encode.

## Validação e limites

72/72 casos únicos, contagem de quadros validada; compilação Python e `git diff --check` passaram. Verificações: identidade SSIM=1, erro constante de 10 níveis → PSNR=28,1308036087 dB; SSIM por faixas equivalente ao vetorizado em imagem aleatória com borda parcial (<1e-12).

A primeira execução esgotou memória nas métricas após 25 casos. SSIM passou a usar faixas de 8 linhas, sem mudar a fórmula; retomada validou hashes da fonte/encoder e ambiente. Tempos foram mantidos; pressão de memória/carga é um limite adicional. Campo legado `ideal_psnr900_db` nos casos anteriores é ignorado nas tabelas/conclusões. Duas rodadas curtas não oferecem intervalo de confiança nem estabilidade prolongada.
