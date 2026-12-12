# #269 / #289 — correção e preparação experimental, 11/12/2026

Base: `fd87384ac5fd5c413c2214bd4e12c8f631379102`, branch `orca/bug269-nvenc`.
Somente worktree; sem carga NVENC, produção, console físico, instalação, serviço ou rede de aplicação.

## Revisão R1 — estado vigente

Decisão segura: NVENC que exige level 4.2 (inclusive 1080p60) fica explicitamente
desligado, sem variável para contornar o bloqueio. `NVENCLevel42Disabled` é lançado
antes de criar/abrir o contexto; o tratamento existente registra essa classe,
resolução/FPS e ativa fallback. Não alteramos SDP nem o comportamento 720p30.
A tabela continua calculando 4.2 como requisito matemático, sem autorizar emissão.
Justificativa: não houve QA autorizado de SDP/receptor/Safari; um opt-in local
não demonstraria capacidade negociada. O fallback software existente não passa
a ser homologado para 1080p60 por esta decisão; o caminho de produto continua
sujeito à seleção/limites preexistentes em webrtc/h264_negotiation.
A matriz futura 1080p60 é planejamento bloqueado: não executar antes de mudança
separada que alinhe SDP/capacidade do receptor e autorize a janela.
Teste `test_nvenc_1080p60_disabled_until_sdp_and_receiver_validation`: vermelho
antes do bloqueio (não lançava), verde depois; nenhum contexto GPU aberto.
As seções abaixo descrevem a rodada original e seus dados de enumeração.

## Revisão R2 — preservação de 720p60

Restaurado level 3.2 para 720p60 (inclusive orientação portrait equivalente),
com limites de 5120 macroblocos/quadro, 216000/s e 20 Mbps Baseline.
720p30 continua 3.1 e 1080p30 continua 4.0 no bitrate padrão.
A decisão anterior de usar 4.0 em 720p60 fica rejeitada nesta rodada: não há
ganho demonstrado nem validação real para justificar a mudança.
Não foi adicionado opt-in para subir esse level. Testes de contexto 720p60
landscape/portrait falharam antes da restauração e passaram após ela.

## Revisão R3 — teste completo do fallback

Adicionada cobertura parametrizada para 4K30 e 1080p120 (fora da tabela), mais
1080p60 (bloqueio R1), atravessando os métodos reais `_encode_frame`, `_open` e
`_open_hardware`. Só o contexto externo de codec e packetização são simulados:
nenhum contexto NVENC é criado, apenas libx264 simulado. Os testes verificam
ausência de exceção externa, warning com classe/resolução/FPS/fallback,
encoder efetivo de software e primeiro quadro IDR. Não alegam suporte real
de software a esses modos nem validam seu SPS; erros reais de software continuam
propagando conforme teste já existente. O fallback fora da tabela já funcionava,
portanto R3 acrescenta cobertura sem mudança de lógica nem vermelho artificial.

Validação desta revisão: comando offline `python -I -B -m pytest -p
no:cacheprovider -o pythonpath=agent agent/tests/test_nvenc_levels.py
agent/tests/test_encoder_framerate.py` usando o ambiente agent-win313.
Resultado: 20 testes aprovados em 1,49s; `git diff --check` sem erros.
Nenhuma mudança no `except` nesta revisão. Rebase com #268 permanece pendente
do merge, preservando `lease.software()` junto da mensagem contextual.

## Fatos observados

- `HardwareH264._open_hardware` escolhia level somente por FPS: 3.1/3.2.
  1080p ocupa ceil(1920/16) × ceil(1080/16) = 8160 macroblocos;
  1080p60 exige 489600 macroblocos/s. Level 3.2 permite 5120 e 216000:
  a configuração era inválida. O teste simula o contexto, não comprova erro do driver.
- Seleção agora usa tamanho arredondado a macroblocos, FPS nominal e bitrate:
  720p30 → 3.1; 720p60 e 1080p30 → 4.0; 1080p60 → 4.2.
  4.1 atende bitrate Baseline acima de 20 Mbps até 50 Mbps em 1080p30.
  720p60 também cabe em 3.2; 4.0 foi escolhido conforme escopo, sem alegar
  que 3.2 seja inválido nesse modo. Modos acima de 4.2 são rejeitados neste caminho.
- Já existia warning no fallback; agora inclui resolução, FPS e classe do erro,
  sem texto arbitrário da exceção. Reset, retry com IDR e propagação de erro de
  software permanecem. Nenhum limite de fallback/orçamento foi substituído.
- `nvidia-smi --query-gpu=name,driver_version --format=csv,noheader`:
  NVIDIA GeForce GTX 1650, driver 621.47. Isso não identifica variante do chip
  nem confirma recursos aceitos por sessão.
- Ambiente de leitura/testes: `E:/LocadoraOnline/_envs/agent-win313/Scripts/python.exe`;
  PyAV 19.0.2, aiortc 1.17.0, libavcodec 63.1.102, libavutil 61.1.102.
  Codec `h264_nvenc` registrado; formatos anunciados incluem nv12 e cuda/d3d11.
  Registro do codec/formato não comprova disponibilidade no hardware.
- Não há `ffmpeg` no PATH. `enumerate_nvenc_options.py` consulta AVOptions das
  DLLs FFmpeg do próprio PyAV: aloca contexto e libera sem `avcodec_open2`.
  Foram enumeradas 122 opções/constantes em `card269_nvenc_options.json`.
  Build anuncia p1–p7, tune hq/ll/ull/lossless, RC constqp/vbr/cbr,
  lookahead, zerolatency, delay e b_ref_mode. Aceitação efetiva continua pendente.
- Configuração de produto preservada: p4, ull, CBR, GOP 60, B-frames 0,
  lookahead 0, delay 0, VBV de um segundo (ou meio segundo com limit_bitrate).
  GOP 60 significa 2s a 30fps e 1s a 60fps.
- Pipeline `webrtc.py` usa VideoFrame/from_ndarray e reformat em caminhos de
  captura; `PresetH264._encode_frame` converte para nv12 se necessário.
  Não é evidência de zero-copy. Nenhuma conversão/cópia foi alterada.

## Hipóteses e único ajuste opt-in

`CONSOLEAGENT_NVENC_PRESET=p1` permite comparar p1 contra p4 somente em novos
encoders do processo de laboratório. Valores aceitos p1–p7; inválidos avisam e
mantêm p4; variável ausente mantém p4. Software/QSV mantêm seus presets.
Hipótese: p1 pode reduzir encode p95 sob concorrência com perda de qualidade.
Não há ganho medido, recomendação de promoção ou suporte confirmado pela GPU.
Rollback experimental: remover a variável e criar novo processo do laboratório;
não reiniciar ConsoleAgent. Não alterar preset, tuning, RC e VBV simultaneamente.
Lookahead/B-frames, AQ, VBR, GOP e VBV menores ficam sem implementação nesta rodada.

## Matriz A/B futura com #273 — não executada

Somente após liberação exclusiva do coordenador, depois da janela #262, com
telemetria normal, sem jogadores e com guards existentes ativos. Subir 1→3→5
somente se a etapa anterior passar; um cenário por vez, interromper por guard,
recurso crítico >=80%, fallback, freeze ou regressão. Respeitar API de orçamento
do #268 quando integrado; esta alteração não cria sessões nem reserva recursos.

| Eixo | Valores |
|---|---|
| A / B | p4 / p1 (somente preset muda; ambos com correção #289) |
| Perfis | 720p30, 720p60, 1080p60; 1080p30 requer extensão separada do laboratório |
| Sessões | 1, 3, 5 |
| Repetições | 3 pares AB/BA por célula, cena/seed e bitrate iguais |
| Tempo proposto | 10s warmup + 60s medidos + cooldown até baseline de recursos |
| Cena | gerador #273: movimento, cortes, texto e detalhe; mesma sequência para A/B |
| Rede | stable primeiro; loss_jitter e variable_bw apenas para candidato aprovado |

Planejamento: 18 células × 3 repetições = 54 execuções em rede estável;
sem executar `--baseline` automaticamente. Cada processo recebe explicitamente
`PYTHONPATH=tests/performance;agent`, `PERF_QA_OPT_IN=1`, teto autorizado de sessões
e preset A/B. Comando do laboratório, apenas na janela autorizada:
`python -m streaming_lab --profile 1080p60 --sessions 1 --encoder nvenc --network stable --duration 60 --warmup 10 --report-dir <diretorio-exclusivo-do-par>`.
Registrar head_commit, ambiente/driver, preset e variáveis não secretas por execução;
diretórios separados impedem sobrescrever cenário A com B.

Capturar encoder efetivo em todas as sessões e erros/fallback; FPS entregue,
encode p50/p95/p99, pacing, freezes >500ms, perda, controle RTT/p95,
latência visual do loopback, CPU/RAM/GPU/VRAM/NVENC e recursos após liberação.
Qualidade: PSNR/SSIM, VMAF se disponível e inspeção subjetiva cega de cenas iguais.
Metas do card: zero freezes >500ms, controle p95<5ms, NVENC encode p95<12ms
a 60fps, perda<0,5%, recursos críticos<80%. Ganho deve exceder variância entre
repetições sem piora de qualidade/latência; não escolher vencedor por uma execução.
Chrome/Safari e latência real controle→imagem exigem QA separado e autorizado;
loopback não homologa console físico, navegador ou rede externa.

## Testes e integração pendente

Vermelho: `test_nvenc_levels.py` inicial teve 5 falhas/1 aprovação antes da correção
(levels de 720p60/1080p30/1080p60/portrait e warning sem contexto).
Verde: 17 aprovações em 1,45s nos testes isolados de levels, bitrate, preset,
QSV, fallback/IDR e erro final, mais `test_encoder_framerate.py`, usando
`PYTHONPATH=agent` e o ambiente acima. Comando: `python -m pytest
agent/tests/test_nvenc_levels.py agent/tests/test_encoder_framerate.py -q`.
Não executado teste real de encoder GPU. Nenhum resultado de desempenho inferido.

Conflito #268/4229d8f: rebase somente após seu merge, preservando integralmente
o limite/orçamento de fallback introduzido nele. Nesta rodada só a mensagem
do warning nessa região mudou; webrtc.py/resource_budget.py não foram editados.
Reexecutar testes de fallback/orçamento do #268 depois do rebase.

NOTA de contrato descoberto: `h264_negotiation.py` anuncia levels 3.1/4.0 em
caminhos PS5; não foi alterado. Negociação SDP e suporte do receptor a 4.2
precisam revisão independente antes de homologar 1080p60 (inclusive Safari).
O ramo ps5_h264 usa PresetH264 e não passou a usar NVENC nesta alteração.
Fallback software mantém sua seleção de level existente, fora do ajuste NVENC;
nenhuma garantia de conformidade 1080p60 desse caminho é feita aqui.
Riscos: preset mais rápido degradar qualidade, driver rejeitar opções anunciadas,
SDP/receptor incompatível com 4.2 e capacidade insuficiente para 3/5 sessões.
Pendentes: janela de carga, QA independente sensível, revisão humana, CI pelo coordenador.

## Referências primárias

- [Tabela de levels no FFmpeg](https://www.ffmpeg.org/doxygen/4.1/h264__levels_8c_source.html)
  (limites Annex A; cálculo de macroblocos, sem atribuir suporte ao hardware).
- [Guia NVENC NVIDIA](https://docs.nvidia.com/video-technologies/video-codec-sdk/13.1/nvenc-video-encoder-api-prog-guide/index.html)
  (capacidades devem ser consultadas; enumeração de build não substitui capability query).
- [FFmpeg/NVIDIA](https://docs.nvidia.com/video-technologies/video-codec-sdk/13.1/ffmpeg-with-nvidia-gpu/index.html)
  (opções e tradeoffs de codificação; não é benchmark desta GTX 1650).
