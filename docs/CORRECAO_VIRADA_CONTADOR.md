# Virada do contador de quadros AV de 16 bits

Branch `fix-virada-frame-index`, base de produção `6b7561a`, correção `e100f14`. Testes offline em worktree isolado, com Python 3.11.9, aiortc 1.17.0 e PyAV 18.1.1 do ambiente de testes de desempenho.

## Medido

A reprodução original do revisor, executada sem alterações contra a pasta de produção e depois contra o worktree, deu **8 OK e 4 FALHA → 12 OK**. A tabela vale separadamente para áudio e vídeo.

| Caso | Quadros entregues em cada execução | Avisos antes | Avisos depois |
|---|---:|---|---|
| Contínuo longe da virada | 4/4 | nenhum | nenhum |
| Contínuo na virada | 6/6 | `(65536, 0)` | nenhum |
| Perda do 65535 | 5/5 | `(65535, 0)` | `(65535, 0)` |
| Perda do 0 | 5/5 | `(65536, 1)` | `(0, 1)` |
| Perda do 65534 ao 1 | 5/5 | `(65534, 2)` | `(65534, 2)` |
| Perda longe da virada | 4/4 | `(102, 104)` | `(102, 104)` |

| Verificação | Antes | Depois |
|---|---|---|
| Suíte completa do agente | 129 passaram em 14,47 s | 159 passaram em 17,38 s |
| 30 testes novos isolados | 14 falharam, 16 passaram | 30 passaram, incluídos na suíte completa |
| Três viradas contínuas, por fluxo | 200.000 quadros íntegros em ordem, 3 avisos falsos | 200.000 quadros íntegros em ordem, zero avisos |
| Semente 65535, três viradas, perdas em rajada, unidades reordenadas e duplicadas | Por fluxo, 127.184 quadros íntegros em ordem, 1.633 avisos para 1.630 lacunas | Por fluxo, os mesmos 127.184 quadros, 1.630 avisos iguais aos do modelo de índices ilimitados |
| Unidades reordenadas na virada e duplicatas pendentes ou atrasadas | Quadros íntegros, aviso falso `(65536, 0)` | Quadros íntegros, nenhum aviso |
| Quadro 0 incompleto | `(65536, 0)` e `(65536, 1)` | Apenas `(0, 1)`, com a mesma entrega |
| Recuperação por FEC simulada | Quadro 0 recuperado, aviso falso `(65536, 0)` | Quadro 0 recuperado, nenhum aviso |
| Protobuf real de ida e volta | `(0, 1)`, `(65534, 65535)`, `(65535, 0)` e `(65536, 0)` preservados | Mesmo resultado |
| Primeiro quadro 1, 0 ou 7 | Entregue nos três casos, com avisos respectivamente nenhum, `(1, 0)` e `(1, 7)` | Mesmo resultado |

Na execução com perdas, o conteúdo foi comparado byte a byte e na ordem com o modelo. Os SHA-256 também coincidiram antes e depois, por fluxo.

- Áudio `5c86ca41e5edbcc1dd9c6dcc0c113828aaef3886e3867ecbea6ca15dd9308627`
- Vídeo `6c6b9ad8acd961a1e0b50da881ae60648f187adce5567d4e54f0b5afb98c94a0`

Ao restaurar temporariamente apenas `av.py` para a versão da base no worktree, voltaram as mesmas 14 falhas e 16 aprovações. O arquivo foi restaurado em seguida para o commit da correção. A verificação com `git merge-tree` e base explícita `6b7561a` passou sem conflito com `f7dcb74` e com a ponta local de `desempenho-consoles`. A integração do passthrough usa outro callback para vídeo, no mesmo caminho de aviso.

## Confirmado no código

`AVPacket` lê `frame_index` e `packet.index` como inteiros sem sinal de 16 bits em campos distintos. `AVStream.handle()` já usa distância modular e meia faixa para ordenar `_pending_frames` e rejeitar quadros antigos em relação a `_flushed_frame`. As chaves pendentes e os valores de `_last_complete` vêm de `frame_index`. O erro reproduzido estava no cálculo do sucessor de `_last_complete` em `_handle_ordered()`.

As únicas linhas de código de produção alteradas estão em `agent/pyremoteplay/av.py`.

| Linha no código final | Justificativa |
|---|---|
| 333, `next_expected = (self._last_complete + 1) & 0xffff` | Calcula o sucessor no espaço de 16 bits. O sucessor de 65535 é 0. |
| 334, `if next_expected != packet.frame_index:` | Detecta lacunas usando o sucessor modular. |
| 335, `self._callback_corrupt(next_expected, packet.frame_index)` | Usa o mesmo sucessor como início do aviso. O fim já vem de um campo de 16 bits. |

O chiaki-ng, em `lib/src/videoreceiver.c`, converte o sucessor para `ChiakiSeqNum16` e usa `chiaki_seq_num_16_gt`. Para um salto de sequência envia `frame_index - 1` como fim. Na falha ao finalizar um quadro, pode enviar o índice do quadro atual. A correção usa a máscara que o próprio agente já emprega e preserva o fim atual. Nenhum trecho do chiaki-ng foi portado. A inicialização do agente com `_last_complete = 0` espera o quadro 1. No chiaki-ng, o vídeo espera 1 e usa comparação serial para decidir o aviso, enquanto o áudio inicializa o próximo índice de reprodução a partir do buffer.

`_last_index` começa em -1 e depois recebe `packet.index`. O cálculo de `_lost` em `_handle_missing_packet()` usa subtração direta e pode ficar negativo quando a lacuna cruza a virada do contador de **pacotes**. `_received` e `_lost` são acumuladores Python, com reinício no código e serialização de congestionamento em campos de 16 bits. O envio periódico de congestionamento está desativado. A correção está restrita ao contador de **quadros**.

`key_pos` é um campo independente de 32 bits e segue direto para a descriptografia, inclusive no CTR nativo. O Protobuf usa campos `uint32` no aviso e, como o teste confirma, aceita e preserva 65536. A validade como índice de quadro precisa ser garantida pelo cálculo anterior à serialização.

## Estimativa

O agente e o chiaki-ng leem a taxa e o tamanho de quadro do cabeçalho negociado para áudio recebido. O chiaki-ng configura 48 kHz e 480 amostras no cabeçalho de áudio de entrada do controle, e o agente tem um teste sintético com esses valores para recepção. Para áudio recebido com esses parâmetros e um avanço de índice por quadro, a cadência é de 100 quadros/s. As duas primeiras viradas seriam cerca de **10 min 55 s** e **21 min 51 s** após o início da mídia. Para vídeo a 30 quadros/s, a primeira seria cerca de **36 min 25 s**. O aviso da terceira rodada apareceu cerca de 656 s após a abertura do decodificador, compatível com a estimativa de áudio. Se houver atraso entre o início da sessão com o console e a abertura da mídia, some esse atraso aos horários previstos.

## Não verificado

O registro histórico não identifica a origem do aviso por fluxo e não confirma os parâmetros negociados de áudio. O comportamento do PS4 ao receber um aviso falso, um início inválido ou um fim diferente requer observação real. O aviso é descrito pelo agente como pedido de quadro-chave. A biblioteca `pyjerasure` estava ausente, portanto o teste de FEC verificou a integração com um decodificador simulado. Os ensaios alimentaram a montagem AV offline, após a etapa de descriptografia, sem medir latência de ponta a ponta ou comportamento de rede real.

## Verificação em sessão real e retorno

Numa sessão de pelo menos 25 minutos, anote o início da sessão com o console e a abertura do decodificador. Nas duas janelas previstas para áudio, compare avisos com outras evidências de perda. O aceite exige ausência de índices acima de 65535, ausência de avisos na virada sem evidência de perda, e continuidade de áudio, imagem e conexão.

```powershell
rg -n -o '(Using Decoder: h264|Sending Corrupt Frame Notification from [0-9]+ to [0-9]+)' <arquivo-do-log>
```

O retorno pode ser feito com `git revert e100f14` no branch de entrega. Isso reverte junto a proteção e seus testes. A publicação e a sessão com o console ficam a cargo do responsável pelo ambiente.
