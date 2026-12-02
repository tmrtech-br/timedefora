# Prompt para o Codex — corrigir a virada do contador de quadros de 16 bits

> Copie tudo abaixo da linha para o Codex. Ele roda na raiz `e:\LocadoraOnline`.

---

## 1. Missão

Corrigir o tratamento da virada do `frame_index` (16 bits) na recepção de áudio e vídeo do ConsoleAgent,
em `locaplay/agent/pyremoteplay/av.py`. A correção está aprovada. Confirme o diagnóstico antes de alterar o código.
Se ele estiver errado, não force a correção: explique o que encontrou.

## 2. Regras

Valem as seções 3 (ambiente de produção) e 4 (regras) de `locaplay/docs/PROMPT_CODEX_IMPLEMENTAR.md`, com estes ajustes:

- Este PC é a produção. O agente roda a partir de `e:\LocadoraOnline\locaplay`: **não edite nem troque de branch ali**.
- Crie um **worktree novo a partir da `main` atual** (esperado `6b7561a`), por exemplo
  `e:\LocadoraOnline\locaplay-virada`, no branch `fix-virada-frame-index`. A `main` é o que está em produção.
  Não parta de `desempenho-consoles`: ele tem mudanças não publicadas, inclusive em `av.py` (commit `f7dcb74`,
  do passthrough). Avise se a sua correção for conflitar com aquele commit.
- Sem merge, push ou publicação. Sem reiniciar serviços, conectar a console ou PSN, acessar o banco de produção,
  abrir `config.json` de produção, `agent/data/` ou arquivos `.dpapi`. Não instale nada nos ambientes de produção.
- Nunca registre chaves, tokens ou dados de conta.
- Teste antes: escreva o teste, veja-o falhar e só então corrija.

## 3. Evidência

Registro de uma sessão real de cerca de 11 minutos (PS4 pela PSN, 29/11):

```
05:38:48 INFO pyremoteplay.receiver: Using Decoder: h264
05:39:23 INFO consoleagent.webrtc: WebRTC console ...: connected
05:49:30 INFO consoleagent.webrtc: WebRTC console ...: closed
05:49:44 INFO pyremoteplay.stream: Sending Corrupt Frame Notification from 65536 to 0
```

- **Observado:** houve um único aviso desse tipo, depois que o vídeo do navegador já tinha fechado. A sessão com o
  console ainda estava aberta. Não houve erro de decodificação registrado durante o vídeo, e o jogador não relatou
  problema de imagem ou som.
- **Confirmado no código:** `frame_index` é lido como inteiro sem sinal de 16 bits (`unpack_from("!H", ...)` em
  `stream_packets.py`). `AVStream.handle()` já compara quadros com `& 0xffff`, mas `AVStream._handle_ordered()` faz
  `if self._last_complete + 1 != packet.frame_index` **sem máscara** e passa `_last_complete + 1` ao aviso. Depois do
  quadro 65535, o quadro 0 é comparado com 65536.
- **Inferência, não confirmada:** o aviso veio do fluxo de **áudio**. O intervalo desde o início bate com 65536
  quadros de áudio a cerca de 100 por segundo. O registro não identifica o fluxo. Se for isso, o áudio vira a cada
  cerca de 11 minutos e o vídeo, a 30 FPS, a cada cerca de 36 minutos. Confira a cadência real no código e no chiaki-ng.

## 3.1 Análise do revisor, com reprodução (confira, não presuma)

**MEDIDO** — `locaplay/docs/evidencias/virada-contador/repro.py` alimenta o `AVStream` do código de produção
(`main` `6b7561a`) com quadros falsos, sem rede e sem FEC. Resultado igual em áudio e vídeo:

| Caso | Quadros entregues | Aviso emitido | Situação |
|---|---|---|---|
| Sem perda, longe da virada | 4/4 | nenhum | correto |
| **Sem perda, na virada** | 6/6 | `(65536, 0)` | **FALHA: falso aviso, idêntico ao da sessão real** |
| Perdeu o 65535 | 5/5 | `(65535, 0)` | passa |
| **Perdeu o 0** | 5/5 | `(65536, 1)` | **FALHA: início fora de 16 bits** |
| Perdeu 65534 até 1 | 5/5 | `(65534, 2)` | passa |
| Perda longe da virada | 4/4 | `(102, 104)` | passa pela regra atual |

("Entregues" conta os quadros enviados no teste; os perdidos de propósito não entram.)

**Leitura:** a remontagem e a entrega não falharam nesses casos; o defeito reproduzido está na conta
`_last_complete + 1` sem máscara. Sem perda, ela produz um falso aviso a cada virada. Com a perda do quadro 0, o
aviso sai com início inválido.

**Impacto, parte NÃO VERIFICADA:** o método `send_corrupt` diz que o aviso pede um novo quadro-chave ao console. Não se
sabe como o PS4 reage a um falso aviso, nem a um início 65536 (nem o que a codificação protobuf faz com ele). Não há
evidência de que tenha afetado imagem ou som nos testes de cerca de 10 minutos.

**Pontos que a reprodução não cobre:** FEC, quadros incompletos, ordem trocada, pacotes atrasados ou duplicados na
virada, conteúdo e ordem dos quadros entregues (ela confere só a quantidade) e o primeiro quadro da sessão.

**Sobre o fim do intervalo:** no caso "perdeu 65534 até 1", o agente envia fim `2`, o quadro que chegou; pela referência
do chiaki-ng, o fim seria `1`. Isso vale também longe da virada (`(102, 104)` contra `103`). É uma questão separada
(seção 4, item 4). Os dois casos "passa" da tabela aceitam o fim atual.

**Descriptografia nativa:** pela leitura do código, `key_pos` não depende do `frame_index`, então não vejo relação.
A reprodução não passa pela descriptografia.

## 3.2 Medições das três rodadas com iPhone (29/11)

Contexto do que está em produção. Mesmo iPhone (Safari, Wi-Fi, controle na tela), Ghost Recon Wildlands, um PS4 pela
PSN, H.264 720p30, ICE direto, cerca de 10 min de vídeo por rodada. Cada rodada acrescentou uma opção, e todas
continuam ligadas. As evidências estão em `locaplay/docs/evidencias/` (`portaoA-20261128`, `rodada1-20261129`,
`rodada2-20261129`, `rodada3-20261129`; em cada uma há `video_metrics.log`, amostras do PC, perfis e `resumo.txt`).

| MEDIDO | Linha de base (`libx264 medium`) | R1: `veryfast` | R2: + limite de taxa | R3: + CTR nativo |
|---|---|---|---|---|
| CPU do agente após o perfil, média / p95 (threads) | 2,17 / 3,31 | 1,11 / 1,39 | 1,02 / 1,31 | 1,01 / 1,31 |
| CPU total do PC no mesmo recorte, média / p95 | 39,5% / 65,8% | 24,7% / 28,7% | 21,9% / 30,9% | 20,3% / 25,2% |
| FPS enviado, média / pior janela de 10 s | 29,93 / 26,04 | 29,99 / 29,50 | 29,99 / 29,46 | 29,99 / 29,50 |
| Bitrate, média / maior janela de 10 s (Mbps) | 3,53 / 12,63 | 3,79 / 18,57 | 3,79 / 4,10 | 3,63 / 3,94 |
| Janelas acima de 4,5 Mbps | 6 de 63 | 6 de 58 | 0 de 60 | nenhuma (máximo 3,94) |
| Codificação por quadro, média (ms) | 9,89 | 3,92 | 3,66 | 3,59 |
| GIL ocupado, perfil de 60 s | 39% | 43% | 44% | 42% |
| Descriptografia segurando o GIL (threads) | cerca de 0,23 | cerca de 0,23 | 0,239 | 0,188 |
| CPU em Python da descriptografia (threads) | não separada aqui | não separada aqui | 0,068 | 0,015 |
| Reconexões do vídeo durante o jogo | 1 (causa desconhecida) | 0 | 0 | 0 |

**Relato do jogador (percepção, não medida):** na R1, imagem e som normais, com um pequeno atraso no controle,
esclarecido como menor que antes; na R2, imagem e som normais e atraso menor que na R1; na R3, imagem e som normais e
atraso menor que na R2. Na R1 houve um print com 22 FPS e 11,1% de perda; as janelas do servidor no período estavam
normais, e o jogador atribuiu provavelmente a ter bloqueado a tela. As três opções foram aprovadas.

**Limites:** uma sessão por rodada, cenas diferentes, um único console, sem Android, sem sessão longa e sem medição de
latência controle–imagem. A R3 não mudou a CPU total do agente de forma relevante e quase não mudou o GIL.

### O que a duração das sessões diz sobre a virada

Tempo contado da linha `Using Decoder: h264` (aproximação do início da mídia). Com 100 quadros de áudio por segundo,
65536 quadros levam **655,4 s**.

| Rodada | Início | Fim da sessão com o console (`stream/stop`) | Duração | Passaria de 655 s? | Aviso de quadro corrompido |
|---|---|---|---|---|---|
| R1 | 00:00:08 | 00:10:31 | cerca de 623 s | não | nenhum |
| R2 | 05:20:53 | 05:31:38 | cerca de 645 s | não | nenhum |
| R3 | 05:38:48 | 05:49:45 | cerca de 657 s | **sim** | `65536 to 0` às 05:49:44, **cerca de 656 s** após o início |

**MEDIDO:** os horários acima. **INFERÊNCIA forte, ainda não confirmada:** o aviso veio da virada do áudio. A R2 parou
cerca de 10 s antes do ponto, e a R3 passou dele por pouco. Os horários têm resolução de 1 s, o registro não identifica
o fluxo, e a cadência de 100 quadros por segundo precisa ser confirmada no código ou em teste. Se for confirmada,
toda sessão com mais de 11 minutos passa por isso, a cada cerca de 11 min no áudio, e a cada cerca de 36 min no vídeo
a 30 FPS. Recomendo registrar no aviso qual fluxo o gerou (`audio` ou `video`), sem nenhum outro dado, para a sessão
real confirmar.

## 4. O que investigar e corrigir

1. Reproduza com `AVStream` isolado: sequência `65533, 65534, 65535, 0, 1, 2`, em áudio e em vídeo, sem perdas. Não
   pode haver nenhum aviso de quadro corrompido e todos os quadros precisam ser entregues, em ordem.
2. Corrija a comparação e os valores enviados no aviso, mantendo tudo dentro de 16 bits.
3. Perdas reais **precisam continuar sendo avisadas**, inclusive na virada. Cubra ao menos: perda antes da virada
   (ex.: some o 65535), perda depois (some o 0), perda de vários quadros atravessando a virada, quadro incompleto,
   recuperação por FEC na virada, pacotes fora de ordem entre 65535 e 0, pacote atrasado de quadro já entregue,
   pacotes duplicados e duas viradas seguidas em sessão longa.
4. Compare com `chiaki-ng-main/lib/src/videoreceiver.c` (`chiaki_seq_num_16_gt`, `next_frame_expected` e
   `stream_connection_send_corrupt_frame`). Lá o fim do intervalo enviado é `frame_index - 1`. O agente envia o
   `frame_index` atual, e há o comentário `# current -= 1 # Could be wrong` em `_send_corrupt`. **Avalie e relate;
   só mude essa semântica com evidência**, em commit separado e com teste. Verifique também o tratamento do primeiro
   quadro da sessão.
5. Revise, no mesmo caminho, outros usos de contadores que viram: `_last_complete`, `_flushed_frame`,
   `_pending_frames`, `_last_index`, `_lost`, `_received`, `packet.index`, o relatório de congestionamento (hoje
   desativado) e o `key_pos` da descriptografia. Confira a largura real de cada um antes de aplicar máscara. Relate o
   que achar; corrija só o que for defeito demonstrado por teste.
6. Confira o que acontece ao codificar a mensagem protobuf do aviso com os valores dos limites.
7. A descriptografia nativa (`remoteplay_native_ctr`) está **ligada em produção**. Não a altere. Se encontrar relação
   entre ela e a virada, comprove com teste.

## 5. Restrições da correção

- Mudança pequena e localizada. Sem refatorar a remontagem de pacotes nem aproveitar para otimizar.
- É correção de defeito: não precisa de opção no `config.json`.
- Não pode aumentar latência, mudar a ordem de entrega dos quadros nem mudar o comportamento longe da virada.
- Há código GPL nesse caminho: registre a origem do que for baseado no chiaki-ng, conforme os avisos do projeto.

## 6. Verificação obrigatória depois da correção

Rode e cole os resultados no relatório, **antes e depois**:

1. **Reprodução do revisor**, sem alterar o arquivo, apontando para cada código:
   `python -B e:\LocadoraOnline\locaplay\docs\evidenciasirada-contadorepro.py <pasta agent>`
   Antes (produção): 4 linhas `FALHA`. Depois (seu worktree): **12 linhas `OK`**. Se a mudança de semântica do fim do
   intervalo (item 4) fizer o script divergir, não ajuste o script do revisor: explique e entregue um teste próprio.
2. **Volta completa do contador:** pelo menos 200.000 quadros seguidos sem perda, áudio e vídeo (mais de três viradas):
   zero avisos, todos entregues, na ordem e com o conteúdo conferido byte a byte.
3. **Perdas aleatórias com semente fixa**, começando perto de 65535 e atravessando várias viradas, com rajadas de perda,
   ordem trocada e duplicados. Compare com um modelo de referência que use números de quadro sem limite de 16 bits:
   toda lacuna real deve gerar aviso, nenhuma lacuna falsa, todos os valores entre 0 e 65535, e nenhum quadro entregue
   fora de ordem ou duas vezes. Compare também os quadros entregues antes e depois da correção com a mesma semente:
   a correção não pode mudar o que é entregue.
4. **Casos da seção 4**, item 3, inclusive FEC na virada. Se a biblioteca de FEC não existir no ambiente de teste, diga
   claramente que esse caso ficou sem cobertura real.
5. **Mensagem do aviso:** codifique e decodifique com o protobuf os limites 0, 1, 65534 e 65535.
6. **Suíte completa do agente**, antes (129 esperados) e depois, sem nenhuma falha nova.
7. **Prova de que os testes pegam o defeito:** com a correção revertida, os testes novos precisam falhar.
8. **Diff final:** liste cada linha alterada fora de testes e justifique.

Depois disso, o revisor vai conferir por fora (reprodução, suíte e diff) antes de publicar. Após publicar, o dono fará
uma sessão real de pelo menos 25 minutos. Critério dessa sessão: nenhum aviso com valor 65536 ou maior; nenhum aviso
de quadro corrompido na hora esperada das viradas sem outra evidência de perda; sem queda, reconexão, falha de som ou
de imagem. Inclua no relatório o comando de busca no registro e os horários aproximados esperados das viradas,
contados a partir do início da sessão com o console.

## 7. Entrega

1. Commits pequenos no branch novo, com os testes (`agent/tests/`).
2. Todos os resultados da seção 6, antes e depois.
3. Relatório curto em `docs/CORRECAO_VIRADA_CONTADOR.md` no worktree, separando **MEDIDO**, **CONFIRMADO NO CÓDIGO**,
   **ESTIMATIVA** e **NÃO VERIFICADO**: causa, o que mudou, o que foi revisado e ficou igual, riscos, como voltar atrás
   e como confirmar em sessão real (o que procurar no registro numa sessão de pelo menos 25 minutos, que passaria por
   duas viradas de áudio, se a inferência estiver certa).

Pare ao terminar. A publicação e o teste com console são comigo. Responda em português do Brasil.
