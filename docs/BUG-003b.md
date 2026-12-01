# BUG-003b — feedback dos analógicos

Branch `fase2/codex-MIRA`, base `02ec3de` (origin/main na execução). Sem teste físico ou publicação.

## Evidência e correção

Antes da correção, `agent/tests/test_bug003b_sticks.py` produziu **3 falhas / 1 sucesso**:

1. Um stream que perde o primeiro datagrama não recebe o estado mantido, mesmo após 201 ms.
2. Alterar o stick dentro da serialização mistura o X anterior com o Y seguinte no mesmo pacote.
3. Um `send_feedback` que lança `OSError` deixa o estado marcado como enviado e impede nova tentativa.

`controller.py` agora captura os eixos sob lock, envia uma cópia e serializa chamadas de envio com outro
lock. A atualização do stick não espera pela rede. Só registra o último estado após envio sem exceção;
reenvia estados iguais após 200 ms, usando o prazo máximo que o worker já tinha. Testes adicionais
exercitam o worker real sem novos movimentos, envios concorrentes com sequências crescentes e a medição
no envio efetivo. Isso demonstra defeitos de transporte, **não comprova a causa do sintoma no PS4**.

Comparação consultada em 01/12/2026: [chiaki-ng, feedbacksender.c](https://github.com/streetpea/chiaki-ng/blob/main/lib/src/feedbacksender.c).
O código consultado usa mutex/cópia, intervalo mínimo de 8 ms e reenvio máximo de 200 ms.
Foi implementada somente a correção reproduzida; não se copiou código do chiaki-ng nem se mudou
o semáforo ou o mínimo não utilizado do pyremoteplay. Mudança GPL-3.0 registrada no NOTICE incorporado.

## Pistas que continuam sem confirmação física

- Chamadas por eixo podem produzir estados intermediários entre X/Y e acordar o worker várias vezes.
  A cópia elimina a alteração durante a serialização; não transforma quatro comandos em uma transação.
  Acúmulo de créditos no semáforo e rajadas como causa da aceleração continuam hipóteses.
- `ConsoleRuntime.input` continua usando o mesmo lock e as mesmas verificações. `stream_status`,
  monitoramento, início/encerramento e operações no pad também o utilizam. A leitura não demonstra
  uma trava periódica durante jogo normal; medir antes de mudar a sincronização de segurança.
- DataChannel já está configurado com `ordered: false, maxRetransmits: 0`; teste da tela verifica
  essas opções. A pista de bloqueio por retransmissão configurada foi descartada. Congestionamento,
  escalonamento, perda de rede e latência do vídeo ainda precisam de observação real.
- TouchGamepad normaliza posição radial, arredonda a 0,01 e atualiza em eventos de ponteiro; não tem
  rampa temporal. ControlState repete a posição no tick de 32 ms. Mouse usa pixels/duração da janela.
  Testes de retenção de posição, jitter e amostragem passaram; não foi demonstrado defeito novo nessas curvas.

## Medição

Eventos `event=input.timing` em `agent/logs/agent.log`, no logger estruturado existente:

| metric | Medida local |
| --- | --- |
| receive_interval | Intervalo entre estados completos aceitos no DataChannel, antes da fila; inválidos e sequências antigas não contam. |
| input_lock_wait | Espera para adquirir o lock de input; resumo emitido após liberá-lo. |
| console_send_interval | Intervalo entre chamadas de envio de estado concluídas pelo controlador direto, incluindo reenvios; não inclui eventos de botão. |

Cada instância mantém até 8192 amostras. O resumo é emitido na primeira amostra após 10 segundos,
com `samples`, `count`, `p50_ms`, `p95_ms`, `max_ms`. Percentis exatos pelo posto mais próximo nas
amostras retidas; se `count > samples`, representam as últimas 8192; máximo cobre toda a janela.
Sem tráfego não há relatório novo; o último trecho menor que 10 segundos não é descarregado ao fechar.
Não há eixos, botões, IP, sessão ou conta no evento. São relógios locais, sem estimar latência de ida
nem entrega confirmada no console. Logs de múltiplas instâncias não identificam sessões.

Por amostra: relógio monotônico, lock curto e atualização O(1); ordenação somente no resumo.
Microbenchmark local (Python 3.13, 100 mil observações, relógio fixo sem log): aproximadamente
0,6 µs/observação; não mede o custo de disco do resumo ou desempenho no PS4.

## Roteiro PS4 + Ghost Recon (pendente do dono)

1. Comparar controle físico direto e Remote Play direto na mesma cena, mantendo iguais as opções de câmera do jogo.
2. No celular, manter o stick direito em 25%, 50% e 100% por 15 s cada; repetir diagonais, inversão
   rápida e soltura. Repetir no PC com movimento de mouse constante, paradas curtas e cliques de R2.
3. Fazer pelo menos três rodadas por dispositivo. Anotar somente tempo aproximado do sintoma e se
   houve início lento, aceleração tardia ou resposta após parar; observar simultaneamente os três resumos.
4. Recepção irregular aponta para tela/rede/escalonamento; recepção regular e espera de lock alta apontam
   para contenção local; ambos regulares e intervalos de envio altos apontam para worker/transporte.
   Cadência regular nas três métricas não descarta latência do vídeo ou comportamento do jogo.
5. Em ambiente de teste isolado, se houver ferramenta de perda UDP, perder um envio de estado mantido
   e conferir recuperação no próximo reenvio (~200 ms mais escalonamento/rede). Não alterar rede de produção.

Botões bloqueados, neutralização de segurança, autenticação e tempo de sessão preservados.
O PR deve receber `sensivel` pelo responsável por abri-lo (concorrência de acesso); Codex não abre PR.

## Validação local

- Regressões novas: perda, snapshot, erro de envio, keepalive no worker, concorrência e métricas.
- Agente: controles, Remote Play direto, logging, isolamento/proteção de jobs e reconexão.
- Tela: `node --test tests/controls.test.cjs` — 30 passaram.
- A rodada adicional de `test_webrtc.py` falhou ao criar a janela: Tcl/Tk não conseguiu inicializar
  `init.tcl`; o teste recebeu quadro 1280×720 em vez da janela 640×360. Teste preservado;
  a validação de captura de janela permanece pendente em ambiente com Tcl/Tk funcional.
