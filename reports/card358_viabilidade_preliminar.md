# Card 358 — viabilidade preliminar, bancada bloqueada

Registro histórico da primeira tentativa. Ambiente corrigido e bancada offline executada;
resultado atual em [card358_qualidade_imagem.md](card358_qualidade_imagem.md).
A Parte B física foi posteriormente cancelada pelo coordenador, sem abertura de sessão.

Data: 15/12/2026. Sessão Orca: f11db11b-cc70-483f-ab5b-1dad0829cab5.
Nenhuma alteração de código, configuração, banco ou serviço de produção.

## Evidências locais

- `nvidia-smi --query-gpu=name,driver_version,utilization.gpu,utilization.encoder,memory.used,memory.total --format=csv`: GTX 1650, driver 621.47, GPU 8%, encoder 0%, memória 1116/4096 MiB. É uma amostra instantânea; não comprova ausência de jogadores nem capacidade simultânea.
- `Get-Command ffmpeg -ErrorAction SilentlyContinue`: sem executável no PATH.
- `python -c "import av"` e `py -3.11 -c "import av"`: `ModuleNotFoundError`. Não implica ausência de PyAV em outros ambientes.
- Coleta somente leitura, sem `collect_and_save`: importação de `telemetry` do controlador e execução de `collect_sample()` seguida de `classify_pressure()`. Resultado: `pressure_level=unknown`, `allow_heavy_ops=false`, métricas CPU/RAM/GPU ausentes nessa coleta. O módulo trata ausência de psutil como amostra incompleta (`telemetry.py:255`). Não instalei dependências nem alterei o controlador.

## Contratos conferidos no checkout

- `agent/remoteplay/psn/media.py:28`, função `stream_options`: pedido PS5 experimental 1080p fixa 30 fps e `quality=very_high`; o pedido não comprova resolução, cadência ou bitrate efetivamente recebidos via PSN. `media.py:97` pede H.264.
- `agent/consoleagent/h264_negotiation.py:28`, `enable_main_for_connection`: negociação local à conexão para Main/Baseline; não oferece High. Depende explicitamente de aiortc 1.17.0. Não se pode ativar High apenas mudando o perfil do encoder.
- `agent/consoleagent/video_encoder.py:19`, `nvenc_level`: calcula níveis até 4.2; `_open_hardware` rejeita explicitamente 4.2. Portanto suporte físico a 1080p60 não equivale a suporte do pipeline.
- `HardwareH264._open_hardware`: Baseline/p4 por padrão; VBV é reduzido a meio segundo quando `limit_bitrate` está ativo. O fallback atual permite libx264: uma futura opção NVENC obrigatória deve falhar de modo explícito em vez de apresentar software como validação de hardware.
- `PresetH264._needs_reset` e `HardwareH264._needs_reset`: variação de bitrate acima de 10% ainda recria o encoder, com janela mínima de dois segundos para hardware. Alterar `bit_rate` em PyAV sem medir o bitstream não comprova reconfiguração efetiva do NVENC.

## Bloqueios e sequência necessária

O AGENTS.md exige proteção dos jogadores e bloqueia carga pesada sob pressão desconhecida. Solicitar ao coordenador um ambiente de medição com dependências disponíveis e telemetria válida em estado normal antes de executar N sessões NVENC ou custo de decode 1080p. Não fiz benchmark e não afirmo limites de sessões, perfis aceitos, throughput ou latência.

Também é necessária confirmação de autorização expressa do owner e janela isolada para console físico/PSN, pois o despacho não contém essa autorização identificável. Captura HDMI, comparação PC/celular, bitrate real de origem e latência de entrada permanecem pendentes; nenhuma medida sintética deve ser apresentada como resultado real.

A fase 1 deve preceder alterações de implementação: medir Main/High × 4.0/4.1/4.2 em 1080p30/60, verificar SPS produzido e decodificação, manter N contextos simultaneamente abertos, medir CPU de decode e CPU/GPU/NVENC por sessão. Só depois definir flags locais por console, negociação simétrica compatível, NVENC obrigatório para o experimento e ajustes individuais com testes antes/depois. Produção permanece no padrão atual.
