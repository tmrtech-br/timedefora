# MEL-0078 — nitidez do vídeo e teste reversível

Análise no worktree `fase5/codex-MEL-0078`, base `7e64cd0`. Sem acesso ao
console físico, banco ou processos de produção. Os dados de 03/12 são o ponto
de partida, não uma medição atual do navegador. Leitura da configuração instalada
restrita às chaves de vídeo: `video_h264_preset="veryfast"` e
`video_h264_limit_bitrate=true`; as demais chaves de vídeo consultadas estão
ausentes e usam os padrões locais (1280, 6000, GPU null, passthrough false,
prefer_h264 false). Nenhum segredo foi copiado.

## Caminho e limites comprovados no código

1. Cadastro → `runtime.target_from`: `resolution`, `fps`, `codec`, `bitrate_kbps`.
   Em `DirectLink.start`, `links.py`, a resolução/FPS chegam a `create_session`,
   mas `bitrate_kbps` não chega como `quality`. O automático da biblioteca usa
   10000 kbps para 720p e 15000 para 1080p (`pyremoteplay/const.py`);
   coincidência com o pedido não comprova aplicação do bitrate cadastrado.
   PS4 comum é limitado a 720p. O caminho PS4 PSN usa `stream_options` e escolhe
   um preset de bitrate menor ou igual ao solicitado; 10000 corresponde a high.
   **PS5 PSN nativo fixa 720p30/medium (6000)** em `remoteplay/psn/native.py` e
   `remoteplay/psn/media.py`; mudar o cadastro não habilita 1080p nessa rota.
2. Recepção → descriptografia → decodificação H.264/HEVC → quadro YUV
   (`links._make_receiver`). O caminho comum **recodifica** para o navegador.
   A captura de janela Chiaki fornece RGB e fica em 30 FPS. Nenhum aumento no
   encoder ou no CSS recupera detalhe que não existe na origem 720p.
3. `webrtc.make_video_track._grab`: quadros YUV maiores que `video_max_width`
   são reduzidos proporcionalmente. Não há ampliação de fontes menores.
   RGB usa amostragem inteira: 1920 com teto 1280 vira **960×540**, não 1280×720.
   É uma limitação adicional do caminho Chiaki; não foi alterada neste card.
4. `video_encoder.SessionBitrate`: alvo inicial 2500000 bps, não o teto.
   REMB do navegador regula o alvo, respeitando mínimo e teto por sessão.
   `server.webrtc` aceita o teto enviado pela API em lugar de `video_max_kbps`.
   `backend/app/services/sessions.webrtc_offer` envia `player_video_max_kbps`
   do painel (padrão 4000). Portanto **6000 local não prova 6000 efetivos**.
   VBV ligado limita picos do libx264 com maxrate=alvo e bufsize=alvo/2;
   não é uma espera de 500 ms inserida no pipeline. Pode restringir detalhe
   em movimento; desligá-lo pode gerar rajadas e agravar travadas.
5. H.264 customizado usa Baseline nível 3.1, zerolatency. Em 60 FPS o hub
   prefere VP8; se negociar H.264 reduz a trilha para 30 FPS. `prefer_h264=true`
   não força H.264 no caminho de 60 FPS. Safari/iPhone e desktop precisam ser
   medidos separadamente; não inferir o codec pelo dispositivo. GPU/preset
   H.264 não afetam VP8. Apenas elevar a largura para 1920 não resolve o
   contrato H.264 negociado nem habilita 1080p seguro.
6. `HardwareH264` oferece NVENC/QSV com B-frames/lookahead desativados e fallback
   libx264 local na sessão em erro. A GTX 1650 informada não comprova que a
   combinação instalada de driver/PyAV exponha `h264_nvenc` funcional.
7. `experimental_h264_passthrough` evita a segunda compressão quando a origem
   H.264 tem perfil/nível compatível com o SDP. `EncodedH264Buffer` solicita IDR,
   limita fila a seis access units, espera até 2 s antes do fallback e abandona
   repasse por perfil incompatível ou banda REMB insuficiente. Repasse não aplica
   a escala nem o teto do encoder à origem; não equivale a bitrate adaptativo
   do console. Fonte HEVC não entra nesse caminho. Risco de congelamento/retomada
   e incompatibilidade impede habilitação padrão.
8. `frontend/src/app/globals.css:605`: `object-fit: contain`, ocupa o player.
   Tela cheia amplia 720p sem criar detalhe; viewport/CSS e densidade física do
   iPhone influenciam a percepção. Comparar `videoWidth/videoHeight` com
   `getBoundingClientRect()` e `devicePixelRatio`, sem mudar CSS para mascarar
   o problema. `ConsoleVideo` mede FPS, bitrate, perda, jitter e RTT via getStats.

## Opções em ordem de ganho esperado e risco

| Ordem | Opção e condição | Ganho | CPU / banda / atraso e risco |
|---|---|---|---|
| 1 | Medir origem, codec, saída, alvo e REMB; comparar tamanho nativo e tela cheia | Identifica o limitante sem mudar mídia | Custo pequeno com diagnóstico; nenhuma nova fila ou espera |
| 2 | Se o alvo bate no teto do painel e REMB permite, A/B 4000→6000 no painel | Menos artefatos em movimento | CPU pode subir; até +2 Mbps por jogador; não adiciona espera, mas saturação pode aumentar atraso/perda |
| 3 | Se encode/CPU é o gargalo e codec é H.264, A/B NVENC em 720p30 | Folga de CPU, potencial estabilidade; nitidez não garantida | Menos CPU, usa GPU; mesma banda alvo; fallback pode voltar à CPU; medir atraso real |
| 4 | Passthrough H.264 em bancada separada, após compatibilidade/IDR/REMB | Evita perda geracional, reduz encode | Decodificação local permanece; banda segue origem (pode ser 10 Mbps); risco de espera até 2 s/fallback |
| 5 | Origem 1080p + saída 1920 + negociação de nível compatível, em card próprio | Maior ganho em detalhe espacial se suportado | 2,25× pixels de 720p; mais CPU/GPU/banda e risco no Safari; PS5 PSN atual não permite |
| 6 | veryfast→medium com mesma banda, apenas havendo folga de CPU comprovada | Compressão potencialmente melhor | CPU sobe, encode pode perder o prazo de 33,3 ms; não recomendado neste i5 sem medição |

Opções 2/3 são condicionais: não aumentar banda se REMB já é o limitante e não
trocar encoder se não há gargalo de CPU. Recomendações de GPU de baixa latência
seguem o [guia oficial NVIDIA](https://docs.nvidia.com/video-technologies/video-codec-sdk/13.1/ffmpeg-with-nvidia-gpu/index.html)
(buffers pequenos; lookahead custa memória/atraso). Perfil/nível precisam respeitar
a negociação descrita no [RFC 7742](https://www.rfc-editor.org/rfc/rfc7742.html).

## Alteração implementada e retorno ao atual

Somente diagnóstico: `origem_resolucao` em `SourceTelemetry.snapshot`, coletado
antes da escala junto da leitura já existente do quadro. Sem copiar pixels,
consultar novamente a fonte, mudar PTS, encoder, bitrate, filas ou temporização.
Fica atrás de **`CONTROL_TRACE_ENABLED=true`**, ajuste de ambiente já existente;
desligado por padrão. `false` preserva o caminho atual. A chave é do ambiente
do processo, não de config.json; o operador decide sua aplicação em manutenção.
Esse ajuste também ativa a instrumentação de controles já existente: coleta
local, sem publicar arquivos brutos. A alteração não aumenta a nitidez sozinha.

Os testes novos falharam antes da implementação por ausência de
`origem_resolucao`; verificam origem 1920×1080, ambas as escalas existentes,
PTS e comportamento ligado/desligado. Ausência da fonte zera o diagnóstico
para null, evitando confundir tela preta de fallback com origem real.

## Configuração exata para o dono/Claude testar futuramente

Somente o operador aplica; nada foi alterado no arquivo instalado.
Registrar os valores atuais do painel antes de qualquer teste. Uma variável
por rodada, mesma cena, mesmo cliente/rede; coletar pelo menos 60 s por rodada.

**A — teto, mantendo o encoder atual:** no painel Parâmetros,
`player_video_max_kbps=6000`, apenas se o atual for menor e REMB sustentar esse
valor. Em config.json manter `video_h264_preset="veryfast"`,
`video_h264_limit_bitrate=true`, `video_max_width=1280`, `video_max_kbps=6000`,
`video_h264_hardware=null`, `experimental_h264_passthrough=false`,
`prefer_h264=false`. Os últimos cinco podem continuar ausentes pois são padrões.
Cadastro de origem: manter resolução/FPS/bitrate existentes; não confundir
`bitrate_kbps` com `player_video_max_kbps`. Retorno: restaurar valor do painel
registrado; não presumir que era 4000.

**B — GPU, separadamente de A:** manter o teto anterior; em config.json mudar
somente `video_h264_hardware="nvenc"` e `prefer_h264=true` para uma origem
**já em 30 FPS**. Manter preset veryfast, VBV true, largura 1280 e passthrough
false. Se a origem atual estiver em 60 FPS, não usar este roteiro como comparação
direta: é necessário um ensaio separado em 30 FPS, sem perder FPS silenciosamente.
Confirmar `encoder=h264_nvenc` nos video_metrics; fallback libx264 não é sucesso
de GPU. Retorno: remover as duas chaves ou usar null/false, respectivamente.

**C — repasse somente em bancada posterior:** `experimental_h264_passthrough=true`,
`prefer_h264=true`, `video_h264_hardware=null`; manter as demais chaves e
confirmar origem H.264/perfil, `encoder=passthrough`, IDR e recepção após perda.
Retorno: passthrough false e prefer_h264 false. Não combinar C com A/B;
não testar 1080p apenas trocando `video_max_width=1920` neste agente.

Na avaliação usar `origem_resolucao`, `resolucao`, `encoder`, `perfil_nivel`,
`bitrate_alvo_bps`, `bitrate_efetivo_bps`, `encode_p95_ms`, banda estimada REMB,
FPS novo/enviado, perda/jitter e RTT, além do tamanho do vídeo/CSS no cliente.
RTT não mede sozinho atraso de imagem/controle: comparar também a percepção do
operador e congelamentos. Reverter ao primeiro aumento repetível de atraso,
travadas, perdas ou queda de FPS em relação à rodada base. Não há garantia de
desempenho real sem esse ensaio em Safari/iPhone e desktop.

## MEL-0062 e pendências para revisão

`94e2e0f` (renovação fora do event loop), `a85bf34` (rajadas de áudio) e
`ebab7e4` (separação A/V padrão) estão na ancestralidade deste checkout.
**`bd42020` (entregar quadro ao chegar) não está**, apesar de existir no
histórico `--all`; não foi integrado nem recriado. Claude deve conferir qual
revisão está instalada antes de atribuir diferenças de atraso a MEL-0078.
Também há mudanças posteriores de mouse no histórico: não foram integradas.

Contratos encontrados fora de config.json: teto global da API/painel e origem
fixa do PS5 PSN. Foram investigados somente por leitura; mudanças nesses
contratos, na escala RGB ou no nível H.264 exigem avaliação de dependências
pelo Claude. CI, teste físico e medição de GPU/navegadores ficam pendentes.

Validação local: Python 3.13 do ambiente compartilhado `_envs/agent-win313`,
aiortc 1.17.0 e PyAV 19.0.2; `PYTHONPATH=agent`, pytest nos módulos
`test_source_telemetry`, `test_media_performance`, `test_protocol_components`,
`test_audio_latency`, `test_audio_bursts` e `test_lease_renewal`: **66 passaram**.
Inclui duas conexões WebRTC locais simultâneas em 30/60 FPS; não usa console.
`git diff --check` passou. `git add` foi bloqueado ao criar `index.lock` no
diretório git externo ao worktree; alterações preservadas na árvore, sem commit,
conforme solicitado. Base continua `7e64cd0`.
