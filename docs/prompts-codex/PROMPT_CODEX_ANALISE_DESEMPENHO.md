# Prompt para o Codex — segunda opinião sobre o desempenho do ConsoleAgent

> Copie tudo abaixo da linha para o Codex. Ele roda na raiz `e:\LocadoraOnline` (`locaplay/` é o produto;
> `chiaki-ng-main/` é o código-fonte de referência do chiaki-ng, somente leitura).

---

## Seu papel

Você é o revisor técnico. Outro assistente mediu o sistema e propôs uma estratégia. Quero que você **conteste essa
análise**, encontre erros e lacunas e proponha caminhos melhores. Não presuma que a análise está certa: confira no
código e, quando der, com medição própria.

Nesta rodada é **somente análise**. Não altere código do produto, não faça commit nem publique, não reinicie API,
agente ou túnel, não mude configuração e não conecte em console nem na PSN. Pode ler o código e rodar testes
isolados que não usem a rede nem o agente em execução. Scripts novos vão para uma pasta temporária.
Os testes de GPU e CPU ocupam o PC: antes de rodar, confirme comigo que não há sessão de jogo em andamento.
Não abra nem imprima tokens, credenciais PSN, arquivos `.dpapi`, `config.json` ou linhas de comando de processos.

## Objetivo do negócio

Atender o **maior número possível de consoles PS4/PS5 em um único PC**, cada um com um jogador remoto pelo
navegador (muitos pelo celular), sem piorar latência, imagem ou estabilidade.

## Ambiente

- Acer Nitro AN515-55: i5-10300H (4 núcleos, 8 threads), 15,8 GB de RAM, GTX 1650 4 GB (driver 621.24), Intel UHD.
- Windows 11 Home, Ethernet 1 Gbps (velocidade da placa; o link de internet não foi medido).
- ConsoleAgent em Python, aiortc 1.17.0, PyAV 18.1.1. API FastAPI e túnel Cloudflare no mesmo PC.
- Consoles ativos usam `remote_play_native` com rota `internet_psn`. O chiaki-ng não participa desse caminho.

## Pipeline atual

Um único processo Python para todos os consoles:
PSN (internet) → recepção e descriptografia → decodificação H.264 na CPU → codificação na CPU → WebRTC → navegador.

Arquivos principais, relativos a `locaplay/agent`:

- `consoleagent/links.py`: sessão, resolução, codec, receptor de quadros e áudio.
- `consoleagent/webrtc.py`: trilhas de vídeo e áudio, negociação, bitrate.
- `consoleagent/server.py` e `consoleagent/runtime.py`: ações, trabalhos por console, verificações.
- `pyremoteplay/stream.py`, `av.py`, `crypt.py`, `receiver/__init__.py`: Takion, remontagem de quadros, correção de erros e decodificação.
- `remoteplay/psn/`, `remoteplay/remote/`: conexão pela PSN.
- `remoteplay/media/encoded_h264.py`: repasse experimental sem recodificar.

## Evidências

Pasta `locaplay/docs/evidencias/desempenho-20261128/`:

- `sessao.jsonl`: amostras a cada 2 s. Sessão das 21:23:47 às 21:34:02; trecho estável de 21:25:30 a 21:32:30.
- `monitor.py` e `resumo.py`: coleta e resumo (`python resumo.py sessao.jsonl 21:25:30 21:32:30`).
- `bench.py`: custo de decodificar e codificar. `nvconc.py`: codificadores NVENC simultâneos.

Rode os testes com o Python do ambiente do agente (`%LOCALAPPDATA%\Timedefora\agent-venv`), usando `-B`.
O `monitor.py` exige `psutil`; não instale nada no ambiente do agente.

### Sessão real: 1 console, trecho estável

| Item | Média | p95 | Máximo |
|---|---|---|---|
| CPU total do PC (inclui cerca de 0,4 thread do coletor) | 43% | 54% | 71% |
| CPU do agente em threads lógicas, de 8 | 2,49 | 3,24 | 4,33 |
| Três threads mais ocupadas do agente, cada uma | cerca de 24–25% | 33–35% | 43–45% |
| RAM do agente | 151 MB | 154 MB | 154 MB |
| Download na Ethernet | 5,19 Mbps | 5,94 | 6,47 |
| Upload na Ethernet | 4,77 Mbps | 7,44 | 31,97 |
| Resposta HTTP do agente | 6 ms | 22 ms | 26 ms |
| GTX 1650: codificação e decodificação | 0% | 0% | 0% |

O processo tinha cerca de 91 threads. Nos primeiros 90 s da sessão o agente usou só cerca de 0,8 thread.

### Teste isolado: 720p, ritmo de 30 fps, 300 quadros sintéticos

| Operação | Threads de CPU por fluxo |
|---|---|
| Decodificar `h264` na CPU | 0,11 (0,17 em velocidade máxima) |
| Decodificar `h264_cuvid` | 0,02 |
| Codificar VP8 do aiortc, 4,5 Mbps | 0,46 |
| Codificar H.264 do aiortc (libx264), 3 Mbps | 1,94 |
| Codificar `h264_nvenc`, 4,5 Mbps | 0,01 |
| Codificar `h264_qsv`, 4,5 Mbps | 0,03 |

NVENC: 12 codificadores 720p30 simultâneos a 30 fps, 0,19 thread no total; a 13ª abertura foi recusada.

### Fragilidades conhecidas destas medições

- Uma única sessão, um jogo, 10 minutos. Nunca houve dois consoles ao mesmo tempo.
- Não foram medidos: codec negociado, FPS entregue, latência de ponta a ponta, temperatura da CPU, uso da Intel UHD
  e divisão do custo dentro do processo (sem profiler).
- Não se sabe o modelo do celular do jogador. Há um indício não confirmado de que era iPhone.
- Imagem do teste isolado é artificial, as taxas diferem entre codificadores e a qualidade não foi comparada.
- Os testes de GPU não mediram VRAM, temperatura nem latência por quadro, e não somaram decodificação com codificação concorrentes.
- A CPU das threads "paradas" dos codificadores e o custo de cópias entre memória e GPU podem não estar bem representados.
- Os números de rede são da placa inteira, não só do agente.

## Análise e estratégia atuais, para você contestar

**Conclusões:**

1. A GPU não é usada porque os codificadores do aiortc usam bibliotecas de CPU e o decodificador é o `h264` de software.
2. O vídeo explica entre cerca de 0,5 (VP8) e 2,1 (libx264) dos 2,49 threads. O restante, entre 0,4 e 2,0, não foi identificado.
3. Com 75% de CPU como teto e 0,5 thread para sistema, API e túnel, sobram 5,5 threads: 4 consoles pedem até
   cerca de 1,35 thread por console; 6 pedem cerca de 0,9.
4. Hoje, a projeção é de 2 consoles, com pouca folga nos picos.
5. VMs não ajudam: não reduzem trabalho, gastam RAM, e dividir GeForce de notebook no Windows 11 Home não é prático.

**Plano proposto, em ordem:**

1. Instrumentar: registrar codec, encoder e FPS; usar `py-spy`, inclusive para ver o GIL.
2. Encoder `h264_nvenc` dentro do aiortc, preferindo H.264, com retorno para o caminho atual.
3. Decodificar com `h264_cuvid`, se não acrescentar latência.
4. Um processo de agente por console, com supervisor.
5. Otimizar o que o profiler apontar; trocar a camada WebRTC por solução nativa só como último recurso.

**Repasse sem recodificar (`experimental_h264_passthrough`, desligado):** pela leitura do código, `next_frame`
entrega apenas o quadro mais novo e pode pular quadros de referência; o início depende de um IDR; não está
demonstrado que se possa pedir IDR ao console; e o bitrate deixa de acompanhar a rede do jogador. Nada disso foi reproduzido.

O plano detalhado está em `locaplay/docs/PROMPT_ESCALA_CONSOLES.md`. Ele é parte do que você está revisando.
Leia também `locaplay/docs/PROMPT_CODEX_REMOTE_PLAY_MULTI.md` para os requisitos de várias sessões e contas PSN.

## Perguntas que quero respondidas

1. Quais conclusões acima estão erradas, exageradas ou sem prova suficiente?
2. Onde está provavelmente o custo que não é vídeo? Aponte arquivos e linhas: laços em Python por pacote, cópias,
   conversões de formato, FEC, criptografia, empacotamento RTP, SRTP, áudio, verificações de imagem, esperas ativas.
3. Há trabalho desnecessário ou duplicado? Exemplos a verificar: decodificação quando ninguém assiste, buffer do
   repasse sendo alimentado com o repasse desligado, excesso de threads de codificação ou decodificação.
4. O NVENC é mesmo a primeira mudança certa? Como integrar ao aiortc sem perder controle de congestionamento,
   pedido de quadro-chave e compatibilidade com Safari no iOS e Chrome? Qual o custo de recriar o encoder quando o bitrate muda?
5. Dá para tornar o repasse sem recodificar confiável? Avalie pedido de IDR no protocolo (compare com
   `chiaki-ng-main/`), mensagens de quadro corrompido, perfil e nível H.264 e adaptação de bitrate pedindo outra taxa ao console.
6. Um processo por console compensa? O que é compartilhado e quebra com vários processos (contas PSN, perfis,
   portas, UDP, GPU, supervisão)? Há ganho real quanto ao GIL, considerando que bibliotecas nativas o liberam?
7. Compare alternativas para o caminho crítico: manter Python com extensões nativas; GStreamer (`webrtcbin`);
   Pion; libdatachannel; ou aproveitar a biblioteca do chiaki-ng. Para cada uma: ganho esperado, esforço, riscos,
   compatibilidade com Windows e licenças (há código AGPL no agente).
8. Linux no mesmo hardware mudaria algo relevante? Considere que a proteção das contas PSN hoje depende de DPAPI, do Windows.
9. Qual número de consoles é realista neste notebook em cada fase? Mostre a conta e as premissas.
10. Que hardware daria o melhor custo por console, se este notebook não bastar? Verifique especificações e limites
    em fontes oficiais antes de citar.

## Formato da resposta

1. **Veredito** em poucas linhas: a estratégia está no caminho certo? O que você mudaria primeiro?
2. **Erros e lacunas** na análise, do mais grave para o menos grave, com a evidência de cada um.
3. **Mapa de custos** do pipeline, com `arquivo:linha`.
4. **Plano revisado** em ordem de retorno: ganho esperado, esforço, risco, como medir e como desfazer.
5. **Experimentos** curtos que confirmem ou derrubem as hipóteses principais antes de investir em código.
6. **Perguntas** que dependem de mim.

Em toda afirmação, separe o que você **mediu**, o que **leu no código** e o que é **estimativa**. Se não conseguir
verificar algo, diga que não verificou. Salve o relatório em `locaplay/docs/ANALISE_CODEX_DESEMPENHO.md`
(é o único arquivo do projeto que você pode criar nesta rodada) e responda em português do Brasil.
