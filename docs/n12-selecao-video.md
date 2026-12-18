# Seleção experimental de vídeo N12

A configuração é local, por console PS5 PSN, e fica desligada por padrão. Em `consoles`, configure `"n12_auto_video": {"enabled": true}` para um console de bancada. Desligar a flag mantém o caminho anterior nas próximas conexões; não altera uma conexão já em andamento.

Parâmetros opcionais: `cpu_limit` (70%), `nvenc_limit` (60%), `loss_percent` (10%), `rtt_ms` (500), `bad_seconds` (10), `good_seconds` (30), `cooldown_seconds` (60) e `max_sample_gap` (2). Os tempos mínimos de degradação, recuperação e intervalo entre mudanças são 10, 30 e 60 segundos. A admissão usa o maior de três intervalos de um segundo de CPU, coletados antes do bloqueio de negociação; amostras ausentes ou com mais de cinco segundos não provam capacidade. O feedback precisa estar recente para acionar uma troca.

Os limites da sondagem N10 são representados por quatro unidades locais: uma sessão 720p30 ocupa uma e uma 720p60 ocupa duas. A reserva é atômica somente no processo do agente; uso de NVENC em outros processos depende da telemetria agregada e não tem arbitragem entre processos. A sondagem não calibrou misturas nem comportamento prolongado em sessões reais. Os valores são provisórios, não garantem capacidade de produção e devem ser revistos após medições do owner no caminho completo com PS5 e navegadores Android/iPhone: perfil/SPS e FPS da origem, uso de NVENC e CPU, REMB, perda, RTT, freezes, latência e estabilidade por quantidade de consoles.

Sem H.264 a nova oferta recebe `n12_codec_incompativel`. Sem capacidade para NVENC e sem folga comprovada de CPU, a nova conexão recebe `n12_capacidade_host`. Uma sessão já ativa preserva o fallback software em caso de falha de hardware, mesmo se a CPU estiver acima do limite; o evento é registrado. Eventos de decisão aparecem no log com prefixo `event=n12`, e contadores ficam associados ao peer enquanto ele existir. N12 não habilita 1080p nem modifica banco de dados.

O retorno ao passthrough exige compatibilidade de SPS comprovada na admissão. Se o SPS estava ausente ou incompatível, uma nova negociação é necessária antes de tentar repasse.
