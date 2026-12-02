# Prompt para o Codex — fase 2: reavaliar com dados reais e aplicar 4 itens

> Copie tudo abaixo da linha para o Codex. Ele roda na raiz `e:\LocadoraOnline`.

---

## 1. Missão

Em duas partes, nesta ordem:

1. **Reavaliar** a análise abaixo, feita por outro assistente sobre a primeira medição real com a sua instrumentação.
   Conteste o que estiver errado, exagerado ou sem prova.
2. **Aplicar 4 itens** (seção 5). A implementação está aprovada. Se a reavaliação mostrar que um item está errado
   ou é prejudicial, não o aplique: explique e proponha a alternativa. Divergências menores não bloqueiam o trabalho.

Valem as seções 3 (ambiente de produção) e 4 (regras) de
`e:\LocadoraOnline\locaplay\docs\PROMPT_CODEX_IMPLEMENTAR.md`. Em resumo: este PC é a produção; trabalhe somente no
worktree `e:\LocadoraOnline\locaplay-desempenho`, branch `desempenho-consoles`; sem merge, push ou publicação; sem
reiniciar serviços, conectar a consoles ou PSN, acessar o banco de produção ou alterar o `config.json` de produção;
não instale nada nos ambientes de produção; nunca registre segredos; teste antes de cada mudança de comportamento;
commits pequenos. Antes de testes que ocupem CPU ou GPU por mais de alguns segundos, confirme comigo que não há jogador.

## 2. Situação do código

- `main` e a produção estão em `a0dfca2` (só a sua instrumentação). O agente em produção grava o registro em arquivo.
- O branch `desempenho-consoles` está à frente: `bf2005b` (isolamento), `bc66e47` (presets e preferência H.264),
  `8ef4855` (NVENC e QSV), `f7dcb74` (passthrough), `7259f8b` (sessões paralelas e bancadas), `271b795` (documentos).
- **Nenhuma otimização foi testada com console real.** Nos testes abaixo, todas estavam fora de produção.
- Verificado por fora nesta data: 128 testes do agente no branch e 121 no commit `a0dfca2` isolado; backend do branch
  com 160 aprovados e 1 falha (`tests/test_roteiros.py::test_roteiro_do_console_do_proprietario`, `KeyError`), a mesma
  que já havia na linha de base.

## 3. Medição real

Evidências em `e:\LocadoraOnline\locaplay\docs\evidencias\portaoA-20261128\`: `video_metrics.log` (janelas de 10 s),
`portaoA.jsonl` (PC e processos), `perfil_iphone\` e `perfil_pc\` (`cpu.txt` e `gil.txt`, pilhas dobradas do py-spy,
60 s cada a 49 Hz), `resumo.txt` e `perf.py` (agrupamento dos perfis).

Um console (cadastro `TESTEPRO`, rota nativa pela PSN), Ghost Recon Wildlands, jogador no Wi-Fi no iPhone.
A rede do outro PC não foi informada.

| | iPhone, Safari | Outro PC (Opera, pelo ícone nos prints) |
|---|---|---|
| Janela com vídeo | 23:04:40–23:15:19, 63 amostras | 23:20:25–23:29:05, 53 amostras |
| Codec e encoder | H.264 `42e01f`, `libx264 medium` | VP8, `libvpx` |
| Decoder, resolução, ICE | `h264`, 1280×720, direto | igual |
| FPS enviado: média / mínimo observado | 29,93 / 26,04 (1 amostra abaixo de 28) | 29,99 / sem amostra abaixo de 28 |
| Bitrate efetivo, Mbps: média / p95 / máximo | 3,53 / 4,84 / **12,63** (6 amostras acima de 4,5) | 3,50 / 4,00 / 4,01 |
| Tempo de codificação, ms: média / p95 médio | 9,89 / 14,86 | 7,30 / 10,43 |
| **CPU do agente, threads: média / p95 / máximo** (recorte abaixo) | **2,17 / 3,31 / 3,53** | **0,87 / 1,03 / 1,10** |
| CPU total do PC: média / p95 (mesmo recorte) | 39,5% / 65,8% | 21,0% / 24,4% |
| CPU do agente na janela inteira: média / p95 | 2,04 / 3,22 | 0,80 / 1,01 |
| RAM máxima do agente | 182 MB | 168 MB |
| py-spy, modo CPU: threads em pilhas Python | 0,73 | 0,70 |
| py-spy, modo GIL | 0,39 | 0,42 |
| Montagem da chave de descriptografia, parte das amostras de GIL | 59,1% (cerca de 0,23) | 65,0% (cerca de 0,27) |

Recortes da CPU: iPhone de 23:08:20 até o fim, depois do perfil e de uma reconexão (115 amostras); PC de 23:24:05 até
o fim, depois do perfil (89 amostras). As médias incluem em volta de 0,37 thread do coletor na CPU total.

Prints do jogador (valores pontuais do navegador): iPhone com 30–31 FPS, RTT 3–24 ms, jitter 10–11 ms, perda 0%,
taxa 1953–3163 kbps. PC com 30 FPS, RTT 24 ms, jitter 15–17 ms, perda 0%, 3904–3971 kbps.

Observações:

- No iPhone, o vídeo WebRTC fechou às 23:07:31 e voltou às 23:07:51, com novo `stream_id`. **A causa é desconhecida**;
  coincide com um minuto em que o jogador tirou um print.
- Antes de conectar, a PSN falhou duas vezes (sem notificação de entrada do console e depois 404). O vídeo conectou
  cerca de 1 min 30 s após o horário da reserva.
- Nos prints do iPhone, o vídeo aparece fora da tela cheia, confirmando a correção `a6eed46`.
- Não houve teste em Android, com 2 consoles, de latência controle–imagem nem avaliação comparativa de imagem.
- Uma sessão anterior, sem instrumentação, mediu 2,49 threads; o codec dela não foi registrado.

## 4. Análise a reavaliar

1. **Vídeo explica a diferença entre aparelhos.** O iPhone custou cerca de 1,3 thread a mais. A principal diferença
   conhecida é o codec (`libx264 medium` contra VP8), compatível com a bancada, em que `medium` custou 1,74 thread.
   *Confusões:* aparelho, cena, momento do jogo e a reconexão também mudaram.
2. **A parte não identificada é pequena.** Com VP8, o agente inteiro custou 0,87 thread.
3. **Novo limite: o GIL em processo único.** Cada console ocupou cerca de 40%. Por soma linear, 2 consoles dariam cerca
   de 80% e 3 passariam de 100%; um processo único dificilmente passaria de 2 com folga. *É extrapolação:* contenção
   não é linear, o py-spy amostra e perturba, e nunca se mediram 2 consoles.
4. **A descriptografia foi subestimada.** A bancada isolada deu 0,045 thread; em sessão real, a montagem do keystream
   (`counter_add` e `gen_iv_stream` em `pyremoteplay/crypt.py`) foi a maior parte do GIL nos dois testes, independentemente
   do codec de saída. Chute: AES nativo baixaria o GIL de cerca de 40% para cerca de 20% por console. **Não medido.**
5. **Picos de bitrate no H.264.** Em `aiortc` 1.17.0, o `Vp8Encoder` define `minrate`, `maxrate` e `bufsize`; o
   `H264Encoder` define só `bit_rate`, `level` e `tune`. No branch, os caminhos NVENC e QSV definem `maxrate` e `bufsize`,
   e não foi encontrado o mesmo no caminho libx264. Hipótese para os 12,63 Mbps. *Alternativas:* quadro-chave após
   reconexão ou PLI, e a forma de contar bytes por janela. Confira nos horários do log.
6. **py-spy não mostra bem o encoder.** As threads nativas do libx264 e do libvpx não aparecem como pilhas Python;
   o custo do vídeo foi inferido pela comparação, não pelo perfil.
7. **Capacidade.** Hoje, a conta dá 2 com iPhone (5,5 ÷ 2,17). Com `preset`, AES nativo e um processo por console,
   a meta de 4 ficaria plausível e 5 talvez. **Nada disso foi demonstrado.**

Na reavaliação, responda também: o que `AVHandler.process_packet` nos perfis representa (espera ativa ou trabalho)?
O laço asyncio no GIL esconde algum custo evitável? Qual medição curta separaria o efeito do codec das demais
diferenças? Qual medição confirmaria ou derrubaria o limite do GIL antes de investir em vários processos?

## 5. Os 4 itens a aplicar

### Item 1 — `preset veryfast` pronto para o iPhone

- Revise e, se preciso, corrija `bf2005b` e `bc66e47`, que precisam poder ir para produção **sem** os commits de
  hardware e passthrough. Prove isso testando esse recorte sozinho. Se a história do branch não permitir, prepare um
  branch próprio para publicação (por exemplo `desempenho-fase2`) com apenas o necessário, na ordem certa.
- Confirme em teste que `"video_h264_preset": "veryfast"` chega de fato ao `libx264` e aparece no `video_metrics`,
  inclusive após reconexão e mudança de bitrate, e que sem a opção o comportamento é o atual.
- Não ligue `prefer_h264`: o PC deve continuar em VP8 neste teste.
- Em bancada, se houver vídeo de jogo gravado, compare `medium`, `veryfast` e `superfast` (CPU, qualidade e tempo por
  quadro). Se não houver, diga o que ficou sem medir; não bloqueie o item.

### Item 2 — Limite de taxa no libx264

- Primeiro verifique a hipótese dos picos com um teste que reproduza bitrate acima do alvo (movimento intenso, mudança
  brusca de cena, quadro-chave) no encoder atual.
- Aplique `maxrate` e `bufsize` coerentes com o bitrate alvo de cada sessão, atualizados quando o alvo mudar.
  Justifique o tamanho do buffer pelo efeito em latência e qualidade e mostre medições antes e depois, em janelas de 1 s
  e de 10 s e no tamanho dos quadros-chave.
- Opção no `config.json`, desligada por padrão. Funciona com e sem preset, no caminho normal e no fallback.
- Se a causa dos picos for outra, relate e trate a causa real.

### Item 3 — Descriptografia nativa

- Alvo: o caminho de **recepção** (`RemoteCipher.decrypt` → `get_key_stream` → `gen_iv_stream`/`counter_add`).
  Não altere GMAC, derivação de chaves nem o envio sem necessidade comprovada pelo perfil.
- O contador do protocolo é um inteiro **little-endian** de 128 bits. Em teste anterior, `AES.MODE_CTR` com o contador
  padrão errou em **500 de 500** posições, e esta construção coincidiu em 500 de 500:
  `Counter.new(128, initial_value=(int.from_bytes(iv, 'little') + key_pos // 16 + 1) % (1 << 128), little_endian=True, allow_wraparound=True)`,
  descartando os primeiros `key_pos % 16` bytes. É só um candidato (23 contra 98 µs por pacote de 1400 bytes naquela
  bancada); compare com alternativas, inclusive reaproveitar a cifra ECB por chave e gerar os blocos sem laço Python por byte.
- Preserve a propriedade atual de **não ter estado** entre pacotes: precisa aceitar pacotes fora de ordem e ser seguro
  entre a thread de mídia e o laço de rede. Qualquer cache precisa ser seguro para isso e isolado por sessão.
- Teste de equivalência byte a byte contra a implementação atual, mantida como referência: muitos valores aleatórios,
  todos os alinhamentos, tamanhos de 0 ao máximo de pacote, `key_pos` grandes, propagação de vai-um por vários bytes,
  virada do contador, ordem embaralhada e chamadas concorrentes.
- Opção no `config.json`, desligada por padrão, com a implementação atual disponível.
- Bancada com taxa e tamanho de pacote realistas e também com duas threads concorrentes, medindo CPU e tempo com GIL.
  Não declare redução de GIL em sessão real sem sessão real.
- Há código GPL nesse caminho: registre a origem da mudança conforme os avisos do projeto.

### Item 4 — Três problemas de tela no iPhone

Vistos em prints reais, no Safari, com o celular em pé. Arquivos em `frontend/src/`:
`app/jogar/[sessionId]/page.tsx`, `app/globals.css`, `components/TouchGamepad.tsx`, `components/ui.tsx`.

1. **O aviso cobre o jogo e o cronômetro.** O aviso "coloque o aparelho na horizontal" usa `Alert`, que vira
   notificação flutuante e fica por cima da página ao rolar. Faça um bloco fixo no fluxo da página, que não cubra nada,
   com o botão **Tela cheia**. Não altere o comportamento dos outros avisos.
2. **Texto de mouse aparece no celular** ("Clique na imagem para usar o mouse como câmera · Esc libera") e cobre o vídeo.
   Não mostre em aparelho de toque sem mouse. Cuidado com tablets ou notebooks que tenham mouse e toque.
3. **Controles na tela se sobrepõem** com o player pequeno em pé (L2 com o direcional, triângulo com R2).
   Escolha uma solução que mantenha o vídeo visível: por exemplo, esconder ou reorganizar os controles fora da tela
   cheia em modo retrato. Na tela cheia, em paisagem, o controle precisa continuar completo, com multitoque, e sem
   permitir PS, Touchpad ou Share quando bloqueados.

Valide com WebKit e Chromium do Playwright em tamanhos de iPhone e Android, retrato e paisagem, com capturas de tela
antes e depois, e confira o computador. Verifique por medida que não há botões sobrepostos nem aviso cobrindo vídeo ou
cronômetro. Capture a tela de verdade: a conferência anterior mediu só o tamanho do player e deixou passar o aviso
flutuante. Separe este item em commit próprio, publicável sem o resto.

## 6. Entregas

1. `docs/REAVALIACAO_FASE2.md` no worktree: para cada ponto da seção 4, **concordo**, **discordo** ou **sem prova**,
   com a evidência; erros nas tabelas; respostas às perguntas; ordem recomendada. Entregue um resumo antes de implementar.
2. Os 4 itens em commits separados, com testes, e a suíte do agente rodada ao final. Rode a do backend se tocar nele.
3. Para cada item: commits necessários, o que pode ser publicado sozinho, opção de configuração e como voltar atrás.
4. `docs/ROTEIRO_TESTE_REAL.md` atualizado, em linguagem para quem não é programador, **uma mudança por vez**:
   - Rodada 1: só `veryfast`, mesmo iPhone, jogo, cena e rede. Comparar com 2,17 threads (p95 3,31), 29,93 FPS e a imagem.
   - Rodada 2: acrescentar o limite de taxa. Comparar picos, qualidade e atraso.
   - Rodada 3: acrescentar a descriptografia nativa. Comparar GIL, CPU e erros de imagem.
   - Depois, 2 consoles, que é o que testa o limite do GIL.
   Para cada rodada, diga o que reprova a mudança.
5. Em todo relato, separe **MEDIDO**, **CONFIRMADO NO CÓDIGO**, **ESTIMATIVA** e **NÃO VERIFICADO**.

Publicação, alteração do `config.json` de produção, reinícios e testes com console são comigo. Pare ao terminar as
entregas. Responda em português do Brasil.
