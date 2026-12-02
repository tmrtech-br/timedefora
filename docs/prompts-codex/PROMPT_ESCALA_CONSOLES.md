# Prompt — máximo de consoles simultâneos em um único PC

> Plano consolidado para revisão e aprovação. O código do ConsoleAgent fica em `agent/`.

---

## 1. Objetivo

Aumentar o número de consoles PS4/PS5 que **um único PC** atende ao mesmo tempo pelo ConsoleAgent
(método `remote_play_native`, rota `internet_psn`), sem piorar a experiência de quem joga.

- Meta da primeira fase: **4 consoles** estáveis a 720p30 no PC atual.
- Meta estendida: **6 ou mais**, somente se as medições mostrarem que é possível.
- Os números acima são metas, não resultados garantidos. Não declare capacidade que não foi medida.

## 2. Ambiente

- Notebook Acer Nitro AN515-55: i5-10300H (4 núcleos, 8 threads), 15,8 GB de RAM, GTX 1650 4 GB
  (driver 621.24) e Intel UHD. Windows 11 Home. Ethernet 1 Gbps.
- Agente Python com aiortc 1.17.0 e PyAV 18.1.1. O PyAV instalado já abre `h264_nvenc`, `h264_cuvid` e `h264_qsv`.

## 3. Como funciona hoje

Um único processo Python faz tudo para todos os consoles:

1. Recebe o Remote Play pela internet (`pyremoteplay` e `remoteplay/psn`).
2. Decodifica o H.264 na CPU (`pyremoteplay/receiver/__init__.py`).
3. Codifica de novo na CPU para o navegador (`consoleagent/webrtc.py`, codificadores do aiortc: libvpx ou libx264).
4. Envia por WebRTC.

A GTX 1650 não participa. Os codificadores do aiortc usam só bibliotecas de CPU. Instalar driver ou mudar
configuração do Windows não altera isso: é preciso mudar o código. O chiaki-ng não faz parte deste caminho.

## 4. Medições

### 4.1 Sessão real: 1 console, jogo em andamento, trecho estável de 7 minutos

| Item | Média | p95 | Máximo |
|---|---|---|---|
| CPU total do PC (com cerca de 0,4 thread do coletor) | 43% | 54% | 71% |
| CPU do agente, em threads lógicas (de 8) | 2,49 | 3,24 | 4,33 |
| RAM do agente | 151 MB | 154 MB | 154 MB |
| Download (todo o tráfego da Ethernet) | 5,19 Mbps | 5,94 | 6,47 |
| Upload (todo o tráfego da Ethernet) | 4,77 Mbps | 7,44 | 31,97 (pico isolado) |
| Resposta HTTP do agente | 6 ms | 22 ms | 26 ms |
| GPU NVIDIA, codificação e decodificação | 0% | 0% | 0% |

Não foram medidos: FPS entregue ao jogador, latência de ponta a ponta, codec negociado, temperatura da CPU e
uso da Intel UHD. Nunca houve teste com dois consoles ao mesmo tempo.

### 4.2 Teste isolado de vídeo: 720p, ritmo de 30 fps, imagem sintética

A imagem é artificial. Use os números para comparar opções, não como custo exato de um jogo.

| Operação | Threads de CPU por fluxo |
|---|---|
| Decodificar H.264 na CPU (atual) | 0,11 (0,17 em velocidade máxima) |
| Decodificar na GTX 1650 (`h264_cuvid`) | 0,02 |
| Codificar VP8 do aiortc na CPU | 0,46 |
| Codificar H.264 do aiortc na CPU (libx264) | **1,94** |
| Codificar na GTX 1650 (`h264_nvenc`) | **0,01** |
| Codificar na Intel UHD (`h264_qsv`) | 0,03 |

Os testes usaram taxas diferentes: VP8 4,5 Mbps, libx264 3 Mbps, NVENC e QSV 4,5 Mbps. Qualidade de imagem não foi comparada.

Concorrência no NVENC: **12 codificadores 720p30 simultâneos**, todos a 30 fps, usando 0,19 thread de CPU no
total (medido até 12 em regime; a 13ª abertura foi recusada). O teste não incluiu decodificação, WebRTC nem jogo.
VRAM e temperatura não foram registradas.

### 4.3 O que isso significa

- Dos 2,49 threads por console, o vídeo explica algo entre cerca de 0,5 (VP8) e 2,1 (libx264).
- O restante, entre 0,4 e 2,0, **ainda não tem dono**. Candidatos: pacotes do Takion, descriptografia, correção
  de erros, empacotamento RTP, SRTP, áudio e verificações de imagem. São hipóteses até o profiler confirmar.
- O tamanho do ganho depende do codec negociado. Há um indício, não confirmado, de que o jogador usou iPhone
  e que o navegador pode ter negociado H.264, o caminho mais caro. Confirme antes de projetar.

### 4.4 Orçamento de CPU

Para ficar em até 75% de CPU: 8 × 0,75 − 0,5 (sistema, API e túnel) = **5,5 threads** para os consoles.
Quatro consoles exigem no máximo cerca de **1,38 thread por console**, na média. Seis exigem cerca de 0,9.
Threads lógicas do mesmo núcleo físico dividem recursos, e a média não cobre picos.

### 4.5 Evidências adicionais e leitura de código

Testes offline em `docs/evidencias/desempenho-20261128/` (`micro.py` recebe a pasta do agente; `preset.py`).
São isolados: não medem disputa pelo GIL num processo com sessão ativa. A imagem de vídeo é sintética.

| Item | Resultado | Prioridade |
|---|---|---|
| libx264 do aiortc sem `preset` (usa `medium`) | `medium` 1,74 thread; `veryfast` 0,40; `superfast` 0,27; `ultrafast` 0,23, com saída perto de 3,1 Mbps. Qualidade não comparada | **Alta**, se o navegador negociar H.264 |
| Espera ativa em `pyremoteplay/av.py` | 0,031 thread e cerca de 1.700 despertares/s sem pacotes; por evento, cerca de 0 | Baixa |
| Descriptografia por pacote | 0,045 thread a 5,2 Mbps (sem contar FEC); AES-CTR nativo, 0,011 | Baixa |
| Buffer do repasse alimentado com a opção desligada | Cerca de 0 thread | Limpeza apenas |
| `set_bitrate` altera constantes globais do aiortc e é chamado a cada oferta (`consoleagent/server.py`) | Lido no código: o limite de um console pode afetar outros | **Alta** antes de 2 consoles |
| Pedido de IDR | chiaki-ng envia `IDRREQUEST` (`lib/src/streamconnection.c`) e o protobuf do agente tem o tipo. Resposta do console não testada | Habilita o repasse |
| PLI e REMB com trilha já codificada | Lido no aiortc: `pack()` ignora o pedido de quadro-chave e o bitrate alvo | O repasse precisa tratar |
| `audio_snapshot()` esvazia a mesma fila da trilha do jogador | Usado pelo teste de vídeo e áudio; durante uma sessão, retiraria áudio do jogador | Correção pequena |

**Armadilha:** o contador do protocolo é little-endian. `AES.MODE_CTR` com o contador padrão errou em 500 de 500
posições. Com `Counter.new(128, little_endian=True, allow_wraparound=True)` coincidiu em 500 de 500.

## 5. Parecer sobre as duas análises

- **MEDIDO** — Em bancada, `veryfast` reduziu o custo do libx264 em 77%, `superfast` em 84,5% e `ultrafast` em 86,8% frente a `medium`. O ganho vale para o encoder nessa fonte sintética. A diferença absoluta entre `superfast` e `ultrafast` foi de 0,04 thread. Compare qualidade e latência antes de escolher. Os resultados de 1,94 e 1,74 thread vêm de ensaios distintos.
- **CONFIRMADO NO CÓDIGO** — `set_bitrate()` altera constantes globais do aiortc e a oferta em `agent/consoleagent/server.py` chama essa função. `audio_snapshot()` usa a mesma fila da trilha em `agent/consoleagent/links.py`. `next_frame()` retorna o último quadro em `agent/remoteplay/media/encoded_h264.py`, o que pode pular referências. A corrupção visual resultante permanece **NÃO VERIFICADA**.
- **CONFIRMADO NO CÓDIGO** — O protobuf do agente define `IDRREQUEST`. A revisão registra que o chiaki-ng envia essa mensagem em `stream_connection_send_idr_request()`. A resposta e o prazo de recuperação de PS4 e PS5 via PSN permanecem **NÃO VERIFICADOS**.
- **HIPÓTESE** — A recodificação é a primeira candidata a reduzir CPU, principalmente se a sessão medida usou H.264. Se usou VP8, é necessário medir o H.264 de ponta a ponta antes de projetar o ganho. Polling, AES e decodificação em GPU ficam condicionados ao perfil integrado.
- A revisão final corrige a ordem do plano anterior. Faça a prova de conceito de passthrough independentemente de multiprocessos. O IDR resolve parte da recuperação. O congestionamento no caminho até o jogador, o perfil H.264 e a continuidade de áudio e vídeo ainda determinam a viabilidade.
- Avalie NVENC e QSV primeiro em sessões completas e separadamente. Só teste distribuição entre GPUs se houver ganho potencial medido. A abertura de 12 encoders vale para aquele ensaio, enquanto o limite operacional depende do pipeline completo.
- Trate isolamento de falhas e ganho de desempenho como requisitos distintos. Um processo único implica um domínio de falha compartilhado. Se sobreviver à queda do processo for requisito para produção, a validação desse requisito depende de workers isolados, mesmo sem contenção relevante do GIL. VMs acrescentam custo e ficam fora do plano neste equipamento.

## 6. Ordem de execução e dependências

Esta rodada entrega análise e planejamento para aprovação. Após aprovação, execute uma etapa por vez, reproduza a linha de base comparável e relate o resultado antes de avançar.

| Etapa | Trabalho e condição para avançar |
|---|---|
| 0. Instrumentação | Estabelecer linha de base real por console antes de alterar o pipeline. Confirmar codec, perfil e nível, preset, encoder, decoder e par ICE selecionado para distinguir conexão direta de TURN. Verificar o papel do Cloudflare Tunnel. Medir FPS em cada estágio, bitrate, filas, descartes, corrupção, tempos de encode/decode, CPU por processo/thread, GIL, RAM, GPU NVIDIA e Intel, VRAM, temperatura, frequência, throttling, perda, jitter, RTT e latência controle–imagem. Combinar py-spy com amostragem nativa do Windows. Medir também o custo do próprio coletor. |
| 1. Software | Reproduzir com vídeo de jogo, mesma resolução, FPS, taxa-alvo, cena e aparelho. Comparar os quatro presets e o codec usado na linha de base. Medir bitrate efetivo, tempo por quadro, artefatos em movimento e nitidez de textos. Usar métricas objetivas quando aplicáveis. Validar o preset escolhido em sessão real e mantê-lo disponível para fallback. |
| 2. Isolamento | Antes de duas sessões, testar duas ofertas e feedback concorrente com bitrates diferentes. Cada sessão deve controlar seus próprios limites e parâmetros. Testar que o diagnóstico de áudio funciona sem drenar a trilha nem alterar a sincronia. Verificar que áudio, vídeo e comandos chegam ao console e jogador corretos. |
| 3. Hardware | Comparar NVENC e QSV em baixa latência, sem B-frames, com GOP, lookahead e perfil adequados. Testar PLI e FIR conforme negociação e suporte efetivo, reação a REMB, custo de alterar bitrate ou recriar encoder, mudanças de resolução, cópias RAM/GPU e conversão YUV420P/NV12. Testar falha de abertura, saturação, reconexões e liberação de recursos antes de considerar distribuição entre GPUs. |
| 4. Escala | Subir um console por vez até quatro. Avançar para seis ou mais somente com margem medida de CPU, GPU, rede e temperatura e após cumprir os critérios da seção 9. Incluir preparação concorrente, troca de jogadores e reconexão. |
| 5. Passthrough experimental | Pode começar após a linha de base, em paralelo à avaliação de encoders. Passa pelas mesmas exigências de isolamento e aceite antes de uso operacional. Ver seção 8. |
| 6. Processos | Comparar processo único, um worker por console e pool quando houver contenção comprovada ou requisito operacional de isolamento. Avaliar supervisor e workers especializados em mídia apenas se trouxerem ganho. Antes de alterar a arquitetura, testar portas, roteamento, recuperação individual, sessões por conta e concorrência de escrita em perfis/contas, preservando DPAPI no mesmo usuário Windows. |
| 7. Otimizações adicionais | Repetir perfil antes de mexer em espera ativa, AES, FEC, áudio, cópias ou decode por GPU. Preservar equivalência do contador AES little-endian em testes offline. Mudança da camada WebRTC exige proposta e aprovação, com revisão de GPL e AGPL. |

## 7. Projeção, fallback e rollback

**ESTIMATIVA.** O orçamento hipotético é de 5,5 threads equivalentes após reservar 0,5 para sistema, API e túnel. Isso dá cerca de 1,38 por console para quatro e 0,92 para seis. Na sessão observada, a diferença entre 43% de 8 threads e 2,49 do agente foi de aproximadamente 0,95 thread, incluindo cerca de 0,4 do coletor. Meça essa reserva ao repetir a linha de base.

| Cenário de CPU | Threads equivalentes por console | Capacidade aritmética |
|---|---:|---:|
| Referência conservadora, custo atual mantido | 2,49 | 2 |
| Intermediário, libx264 veryfast | 1,15 | 4 |
| Intermediário, superfast / ultrafast | 1,02 / 0,98 | 5 |
| Otimista, NVENC / QSV | 0,76 / 0,78 | 7 |
| Passthrough | A medir | A medir |

As linhas de otimização subtraem 1,74 thread de 2,49 e somam o custo isolado do novo encoder. Dependem de a sessão original ter usado libx264 medium, do custo em jogo ser comparável e de a escala ser linear. Se a sessão usou VP8, descarte essas linhas. Até aqui, a evidência de operação real abrange **um console durante sete minutos**.

**Fallback.** Selecione o encoder por sessão de acordo com compatibilidade e recursos medidos. Avalie NVENC e QSV como alternativas e libx264 otimizado dentro do orçamento de CPU. Reserve capacidade para sessões já abertas e limite novas admissões se a alternativa estiver saturada. Valide reinicialização, novo IDR e eventual renegociação antes de admitir troca durante o jogo.

**Rollback.** Cada otimização fica atrás de opção no `config.json`, com caminho atual disponível. Se houver regressão de FPS, latência, estabilidade, imagem ou áudio, retire a opção do próximo ciclo de sessões e repita a linha de base. Qualquer reinício precisa aguardar o fim de sessões e preparações.

**Rede e equipamento.** As medições de uma sessão sugerem planejar cerca de 30 Mbps de upload e 24 Mbps de download para quatro consoles e 45/36 Mbps para seis, mais margem. Meça o link real com cabo, inclusive quando a mídia usar TURN. Use primeiro o notebook atual, ligado à tomada e ventilado. Compare desktop e segundo PC somente após medir o limite térmico e o custo por console atendido.

## 8. Prova de conceito de passthrough

1. Instrumentar `IDRREQUEST` e medir tempo até o primeiro IDR em PS4 e PS5 via PSN. Testar entrada tardia, reconexão e perdas. Confirmar os feedbacks do navegador que chegam ao sender e limitar a frequência de pedidos.
2. Testar fila limitada de access units em ordem de decodificação, timestamps, RTP e tratamento de SPS/PPS. Em estouro ou descontinuidade, recuperar em ponto decodificável com novo IDR. Simular perda e atraso antes de usar consoles reais.
3. Validar perfil, nível, modo de empacotamento e imagem em Safari no iPhone e Chrome no Android. Testar áudio sincronizado e queda de banda. Investigar se o console adapta o bitrate durante a sessão. A presença de mensagens de qualidade ou congestionamento deixa essa capacidade **NÃO VERIFICADA**.
4. Se o bitrate da origem exceder a capacidade do jogador e não houver adaptação comprovada, usar transcodificação por sessão com o fallback da seção 7. Medir CPU e latência do gateway com e sem decodificação local contínua. Para decodificação sob demanda, iniciar em IDR e manter as referências enquanto preparação, OCR, captura ou diagnóstico estiverem ativos.

## 9. Critérios de aceite

- Começar com 10 minutos funcionais. Medir 1, 2, 3 e 4 consoles com movimento e manter pelo menos 30 minutos no nível máximo. Para liberar o nível pretendido em produção, passar por 2 horas de teste térmico, 8 horas de resistência e 24 horas de validação final.
- CPU total média até 75% e p95 até 90%. Por jogador, pelo menos 28 FPS entregues em 95% das janelas de um segundo, zero quedas inesperadas e zero trocas de comandos, áudio ou vídeo entre sessões. Comparar latência controle–imagem mediana e p95 com a base de um console usando o mesmo método, jogo e dispositivo. Preservar qualidade visual, áudio e sincronia.
- Testar PS4 e PS5, iPhone, Android e desktop, cenas de movimento intenso, perda de pacotes, redução de banda, preparação concorrente, fallback, reconexão e recuperação de recursos após encerrar sessões. Se houver workers, derrubar um sob carga e verificar que as demais sessões continuam. Com processo único, a sobrevivência à queda do processo fica pendente.
- Registrar quais ensaios usaram consoles reais e quais usaram gravações. Gravações servem para medir carga computacional. O aceite exige consoles reais e validação em iPhone e Android.

## 10. Limites desta rodada

Preservar código do produto, configuração, serviços, credenciais e arquivos DPAPI durante esta análise. Conexões a consoles ou à PSN, instalação de dependências e testes intensivos dependem de autorização e, para testes intensivos, de confirmar que não há jogadores usando o sistema. Preservar a suíte existente, criar testes antes de cada mudança de comportamento e apresentar o plano para aprovação antes de implementar, publicar ou fazer commits.

