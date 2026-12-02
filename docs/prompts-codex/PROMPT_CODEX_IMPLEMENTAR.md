# Prompt para o Codex — implementar o plano de desempenho

> Copie tudo abaixo da linha para o Codex. Ele roda na raiz `e:\LocadoraOnline` (`locaplay/` é o produto;
> `chiaki-ng-main/` é o código-fonte de referência do chiaki-ng, somente leitura).

---

## 1. Missão

Implemente o plano para atender **o máximo de consoles PS4/PS5 em um único PC**. A implementação está
**aprovada**. Faça todo o trabalho que não depende de console real, jogador ou decisão minha, sem parar entre
as etapas. Pare apenas nos portões da seção 8.

Leia antes, em `e:\LocadoraOnline\locaplay\docs\`:

1. `PROMPT_ESCALA_CONSOLES.md`: plano-base, com medições, parecer, ordem, passthrough e critérios de aceite.
2. `PROMPT_CODEX_ANALISE_DESEMPENHO.md`: contexto, ambiente e fragilidades das medições.
3. `PROMPT_CODEX_REMOTE_PLAY_MULTI.md`: requisitos de várias sessões e contas PSN.
4. `evidencias\desempenho-20261128\`: amostras da sessão real e scripts de medição.

**Onde este prompt divergir do plano-base, vale este prompt.** Ele substitui a seção 10 e o trecho da seção 6
que diz que a rodada é só de análise. Confira no código atual toda afirmação dos documentos antes de depender dela.

## 2. Respostas do dono do projeto

| Pergunta | Resposta |
|---|---|
| Celulares | iPhone e Android. Os dois precisam funcionar. Não há registro de qual deles recebeu qual codec na sessão medida. |
| Equipamento disponível para teste | Apenas **2** consoles e contas PSN correspondentes. Confirme comigo modelos (PS4 ou PS5) e contas antes de planejar testes reais. |
| Internet | **Upload de cerca de 800 Mbps** com cabo (informado pelo dono). Download e método de medição não informados: registre os dois sentidos na linha de base. |
| Prazo para operar com cliente | Ainda não definido. |

Consequências:

- O aceite com consoles reais vai **até 2 simultâneos**. De 3 em diante, só teste de carga com fontes gravadas,
  sempre identificado como simulado. A meta de 4 continua **não comprovada** até existirem 4 consoles reais.
- O upload informado tem ampla folga: 4 consoles pedem cerca de 30 Mbps e 6 cerca de 45 Mbps. A banda do link não
  deve ser o limite nessa escala. Perda, jitter e o caminho até cada jogador continuam precisando de medição.
- Sem prazo definido, priorize: segurança e isolamento de 2 sessões, redução de CPU e só depois escala.

## 3. Ambiente de produção na mesma máquina — leia com atenção

Este PC **é a produção**. A API e o agente rodam a partir de `e:\LocadoraOnline\locaplay`, e um `push` na `main`
publica o site na Vercel. A API reinicia sozinha se o processo cair e passa a carregar o código que estiver na pasta.

- Trabalhe em um **git worktree separado** (por exemplo `e:\LocadoraOnline\locaplay-desempenho`), em um branch novo
  `desempenho-consoles`, criado a partir de `main`. Não troque de branch nem edite código na pasta de produção.
- Os documentos em `docs/` podem ainda não estar no git: leia-os na pasta de produção.
- Não copie para o worktree `agent/config.json`, `agent/data/`, arquivos `.dpapi` ou qualquer credencial.
  Testes usam configuração e dados falsos.
- Não instale nem atualize pacotes no ambiente do agente em produção (`%LOCALAPPDATA%\Timedefora\agent-venv`)
  nem no da API. Crie ambientes próprios, com as mesmas versões; fixe aiortc 1.17.0 e PyAV 18.1.1.
- Está autorizado instalar nesses ambientes separados: dependências do projeto, `pytest` e `py-spy`.
- Não reinicie API, agente ou túnel, não conecte a consoles ou à PSN, não acesse o banco de produção e não aplique migração.
- Antes de qualquer teste que ocupe CPU ou GPU por mais de alguns segundos, confirme comigo que não há jogador usando o sistema.

## 4. Regras

1. **Sigilo:** nunca registre tokens, credenciais PSN, chaves, PIN, `Authorization`, SDP completo com credenciais de
   TURN nem linhas de comando de processos em logs, perfis, relatórios, testes ou commits. Mascare endereços IP de
   jogadores. Não abra nem imprima `.dpapi` ou `config.json` de produção. Revise a saída do `py-spy` antes de salvar.
2. **Teste antes:** para cada mudança de comportamento, escreva o teste, veja-o falhar e só então implemente.
   Rode a suíte do agente antes de mudar qualquer coisa e registre falhas que já existiam. Nada pode piorar.
3. **Opção e retorno:** cada otimização fica atrás de opção no `config.json`, **desligada por padrão**. Desligada,
   o comportamento precisa ser o atual. Documente em `config.example.json`. Correções de isolamento não precisam de
   opção, mas precisam de teste.
4. **Commits pequenos**, um por etapa ou correção, no branch de trabalho. **Sem merge, sem push e sem publicar.**
5. Em tudo que relatar, separe **MEDIDO**, **CONFIRMADO NO CÓDIGO**, **ESTIMATIVA** e **NÃO VERIFICADO**.
6. Não declare ganho ou capacidade sem medição. Resultado de bancada não é resultado de sessão real.
7. Se uma etapa não trouxer ganho, diga, mantenha desligada ou remova.
8. Preserve as proteções existentes contra acesso concorrente, o DPAPI no mesmo usuário Windows, o bloqueio dos
   botões PS, Share e Touchpad e o isolamento de comandos, áudio e vídeo por sessão.
9. Há código GPL e AGPL no agente e no chiaki-ng. Ao portar lógica, registre a origem e a licença. Trocar a camada
   WebRTC exige proposta e minha aprovação.

## 5. O que implementar, nesta ordem

### 5.1 Instrumentação mínima (0A) — registro ligado por padrão, sem mudar o processamento

- Por sessão de vídeo: codec negociado, perfil e nível, encoder, preset, decoder, resolução, FPS recebido do console
  e enviado ao jogador, bitrate alvo e efetivo, tempo de codificação (média e p95), quadros descartados, tipo do par
  ICE escolhido (direto ou TURN) e família do aparelho (iOS, Android ou desktop), sem guardar o user agent completo nem IP.
- O custo do registro precisa ser desprezível: agregue em intervalos, nada de linha por quadro ou pacote.
- Script de perfil com `py-spy` (CPU e GIL) e roteiro de uso, em ambiente separado. Combine com CPU por thread.
- Atualize o coletor das evidências para incluir esses dados e medir o próprio custo.
- Documente como medir **latência controle–imagem**: filmar o controle e a tela do aparelho no mesmo quadro, em
  câmera lenta, com várias repetições, mesmo jogo, cena, aparelho e rede; relatar mediana e p95.

### 5.2 Isolamento antes de duas sessões

- `set_bitrate()` altera constantes globais do aiortc: torne limites e bitrate **independentes por sessão**, com teste
  de duas ofertas simultâneas com tetos diferentes e feedback concorrente.
- `audio_snapshot()` consome a fila usada pela trilha do jogador: o diagnóstico não pode retirar áudio.
- Teste duas sessões falsas em paralelo e comprove que comandos, áudio e vídeo não se cruzam. Procure outros
  estados globais ou compartilhados (módulos de codec, contas e perfis PSN, portas, arquivos, GPU) e relate.

### 5.3 Preset do libx264

- O aiortc 1.17.0 fixa as opções no código e não define `preset`. Faça uma adaptação isolada, presa a essa versão,
  que falhe de forma segura para o encoder original se a versão ou a assinatura mudar.
- Opção para `medium` (atual), `veryfast`, `superfast` e `ultrafast`.
- Meça em bancada com **vídeo de jogo gravado ou fonte realista**, mesma taxa e FPS: CPU, bitrate efetivo, tempo por
  quadro e qualidade (VMAF, SSIM ou PSNR). Se não houver gravação, peça uma a mim e não trate imagem sintética como jogo.
- **Se a sessão usar VP8, o preset não tem efeito.** Implemente opção para preferir H.264 na negociação, com retorno
  para VP8, e compare o consumo **total** dos dois. No teste sintético, VP8 custou 0,46 e H.264 `veryfast` 0,40 thread:
  não presuma ganho com a troca.

### 5.4 Codificação por hardware

- Encoders `h264_nvenc` (GTX 1650) e `h264_qsv` (Intel UHD), comparados separadamente, em baixa latência, sem
  B-frames e sem lookahead. QSV pede NV12: inclua o custo da conversão na medição.
- Preserve empacotamento RTP, perfil compatível com Safari no iOS e Chrome, PLI e FIR (quadro-chave), reação a REMB,
  mudança de resolução e liberação do encoder ao reconectar ou encerrar. Meça o custo de recriar o encoder quando o
  bitrate muda mais de 10%; evite recriações em excesso.
- Falha ao abrir, limite de sessões ou erro durante a sessão: volta para libx264 otimizado, com aviso visível, sem
  derrubar as sessões abertas. Limite novas entradas se a alternativa não couber no orçamento de CPU.
- Refaça `nvconc.py`: conte quadros **produzidos**, meça latência por quadro, VRAM e temperatura, com patamares longos
  e um processo por ensaio. Refaça `bench.py` com a mesma fonte e taxa para todos e conversões incluídas.
- Só distribua entre as duas GPUs se a medição mostrar ganho.

### 5.5 Passthrough experimental (sem recodificar)

Siga a seção 8 do plano-base. Mantenha **desligado**. Implemente e teste offline:

- Fila limitada de access units **em ordem** (hoje `next_frame()` entrega o mais novo e pode pular referências),
  com SPS e PPS, timestamps e RTP corretos.
- Pedido de IDR ao console: compare com `chiaki-ng-main/lib/src/streamconnection.c`
  (`stream_connection_send_idr_request`) e com o uso em `videoreceiver.c`. Limite a frequência dos pedidos.
- Ligar PLI e FIR do navegador ao pedido de IDR: com trilha já codificada, o aiortc ignora quadro-chave e bitrate alvo.
- Detecção de descontinuidade, estouro e recuperação em ponto decodificável.
- Retorno para recodificação quando o bitrate do console exceder a rede do jogador.
- Não alimentar o buffer do repasse com a opção desligada.
- Decodificação local sob demanda só depois de comprovar preparação, OCR e diagnóstico funcionando a partir de um IDR.

Não está demonstrado que o console responde ao pedido de IDR pela PSN. Isso só se comprova no portão B.

### 5.6 Processos e outras otimizações — avaliar, não presumir

- Escreva a análise de um processo contra um worker por console e contra um pool: portas, supervisão, recuperação
  individual, sessões por conta e escrita concorrente em contas e perfis. **Só implemente** se o perfil mostrar
  contenção ou se eu declarar que isolamento de falhas é requisito.
- Espera ativa, AES, FEC, cópias, áudio e decodificação na GPU: nos testes isolados, espera, AES e buffer somaram
  menos de 0,1 thread. Só mexa se o perfil de sessão real mostrar peso relevante.
- Se mexer no AES: o contador do protocolo é **little-endian**. O `AES.MODE_CTR` padrão errou em 500 de 500 posições.
  Exija teste de equivalência byte a byte, inclusive com pacotes fora de ordem e virada do contador.
- Máquinas virtuais estão fora do plano.

## 6. Capacidade e admissão

- Orçamento de referência: CPU total média até 75% e p95 até 90%.
- Proponha (sem ativar) um limite de sessões simultâneas por agente, configurável, com mensagem clara quando atingido.
  Verifique como a API reserva consoles para não vender mais sessões do que o PC suporta; se precisar mudar a API ou o
  banco, apenas proponha.
- As projeções de 4, 5 e 7 consoles do plano-base são só conta de CPU e dependem de hipóteses não confirmadas.

## 7. Entregas

1. Branch `desempenho-consoles` no worktree, com commits pequenos e testes.
2. `docs/RELATORIO_DESEMPENHO.md` no worktree: o que foi feito, resultados de bancada com condições, falhas da suíte
   antes e depois, achados que contradizem o plano, o que ficou **NÃO VERIFICADO** e projeção atualizada.
3. `docs/ROTEIRO_TESTE_REAL.md`: passo a passo para eu executar cada portão, escrito para quem não é programador,
   com o que ligar no `config.json`, o que observar no iPhone e no Android, critérios de aprovação e como voltar atrás.
4. Opções novas documentadas em `config.example.json`.

## 8. Portões — pare e me peça

Antes de cada portão, entregue o roteiro e espere. Eu decido quando levar o código para a pasta de produção e reiniciar.

| Portão | O que depende de mim | O que se decide |
|---|---|---|
| A. Linha de base | Levar só a instrumentação (5.1) para produção; 10 min no iPhone e 10 min no Android, mesmo jogo e cena | Codec por aparelho, mapa real de custos, o que vale otimizar. Substitui as hipóteses |
| B. Um console | Sessões com cada opção ligada, uma por vez; teste de IDR do passthrough em cada modelo de console | Preset, encoder e viabilidade do passthrough, por CPU, imagem, latência e áudio |
| C. Dois consoles | Duas sessões simultâneas, um iPhone e um Android | Isolamento, custo por console, reconexão, queda de rede |
| D. Resistência | Janelas para 30 min, 2 h, 8 h e 24 h com os 2 consoles | Liberação para operação com até 2 consoles |
| E. Publicação | Minha aprovação explícita | Merge na `main`, push e reinício, nunca com sessão ou preparação em andamento |

Você pode implementar e testar offline os itens 5.2 a 5.5 antes do portão A, porque ficam desligados por padrão.
As escolhas de configuração final só depois dos portões. Para o portão A, mantenha a instrumentação em commits
separados, que possam ir sozinhos para produção.

## 9. Critérios de aceite

Valem os da seção 9 do plano-base, com o limite de 2 consoles reais: pelo menos 28 FPS entregues em 95% das janelas
de um segundo; nenhuma queda inesperada; nenhuma troca de comando, áudio ou vídeo entre sessões; latência não pior
que a base de um console, medida pelo método da seção 5.1; imagem, áudio e sincronia preservados em iPhone e Android.

## 10. Como começar

1. Confirme que entendeu os limites das seções 3 e 4 em poucas linhas.
2. Crie o worktree e os ambientes, rode a suíte atual e registre a situação inicial.
3. Siga a seção 5 na ordem. Ao fim de cada item, relate em poucas linhas e continue.
4. Pergunte só o que bloquear o trabalho, e siga com o que não depender da resposta.

Responda sempre em português do Brasil.
