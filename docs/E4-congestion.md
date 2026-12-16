# E4 — feedback CONGESTION experimental para PS5

Por padrão `ps5_congestion_feedback: bool = False`. A configuração é **local e por
console**, em `consoles.<chave>.ps5_congestion_feedback`, validada estritamente como
booleano. Usa `resolve_console_flag`: UUID da URL, identificador de transporte e
nome confirmado único, nessa ordem; `false` explícito vence aliases. Não aceita
ativação pela oferta do jogador. Exemplo sem dados reais:

```json
{"consoles": {"PS5-BANCADA": {"ps5_congestion_feedback": false}}}
```

Ligada apenas no PS5, agenda o primeiro feedback cerca de 200 ms após os headers
AV/STREAMINFO, depois mantém intervalo mínimo de 200 ms pelo relógio monotônico.
Usa `_sync_run_io` e o loop proprietário do UDP. Não sobrepõe envios. Desligada
não agenda callbacks e não gera pacotes novos. Um INFO por sessão registra
`ps5_congestion aplicado=true|false`.

O pacote de 15 bytes calcula o GMAC com seus campos GMAC e key_pos zerados,
depois grava ambos. Os contadores são consumidos atomicamente por intervalo:
received soma unidades observadas; no vídeo, lost conta fontes realmente não
entregues após FEC, nunca fontes recuperadas ou paridade ausente de AU completa.
Uma AU de vídeo inteiramente ausente conta conservadoramente uma
unidade por quadro pulado, pois seu tamanho não está disponível. Áudio continua
incluído, como no caminho anterior. Valores negativos são eliminados e os campos
transmitidos são limitados a 65535, sem wrap. FEC e entrega de mídia não mudam.
O lock e a contagem nova só existem no AVStream com a flag aplicada. Com a flag
off, os contadores mantêm a aritmética anterior; não há lock ou varredura extra
das unidades fonte, nem atribuição de flag ao receptor. O clamp do serializer
atua apenas no pacote CONGESTION, que não é criado nesse caminho desligado.
Limitação: um frame de áudio inteiramente perdido não entra no lost; conserva-se
a contagem de áudio legada, sem estimar os pacotes de frames que não chegaram.

Se `lost > received * 0.05` por três janelas consecutivas (inclusive lost positivo
com received zero), a terceira janela não é enviada e o feedback para pelo resto
da sessão. Janela saudável reinicia a sequência. Erro de envio também desarma o
feedback. Log: `congestion_parado motivo=perda|erro_envio`, sem exceções ou segredos.
As guardas preexistentes de falha real do transporte continuam válidas.

`perf_summary` acrescenta `congestion_sent_n`, `congestion_received_sum` e
`congestion_lost_sum` por janela de telemetria, incluindo os primeiros envios
anteriores à criação do coletor; somam apenas envios concluídos e valores de fio.
`flags.ps5_congestion_feedback` registra o experimento aplicado. A flag permanece
true mesmo se o kill switch atuar; o log informa a parada.

## Fatos e hipóteses

Fatos locais do relatório F1.3b: o agendamento anterior estava comentado; o MAC
incluía key_pos; o intervalo seria de cerca de 500 ms; a perda incluía paridade
ausente. Fato público relatado: chiaki-ng usa 200 ms e zera key_pos para o MAC.
Oficial E5b: 8,2 Mbps por volta de 5 s e aproximadamente 12 Mbps por volta de 10 s;
agente B1–B3: 4,7–6,5 Mbps nos primeiros 10 s e cerca de 11 Mbps após 20 s, com
AUs incompletas e rajadas RTP. Aceleração da origem por feedback é hipótese.
Não houve validação física nesta implementação.
**HIPÓTESE:** a compatibilidade deste GMAC com o PS5 real ainda não foi provada.
O vetor de teste foi escrito pelo autor, usa dados artificiais e cálculo de
referência independente do serializer; não é vetor oficial do chiaki-ng nem da
Sony. Ele verifica o buffer e a consistência criptográfica offline, não o aceite
pelo console. O A/B físico com o owner decide o comportamento real.

Transcrição da seção 8 de `F1.3b_handshake_ps5.md`:

## 8. O que NÃO está provado

- Que o PS5 reaja a CONGESTION acelerando a rampa (nenhuma sessão do agente com CONGESTION foi medida).
- Que o PS5 verifique o GMAC do CongestionPacket.
- Que o cliente oficial da Sony envie CONGESTION igual ao chiaki-ng.
- Que a diferença E5b (Wi-Fi/PC) vs B1-B3 (agente/PS5) seja de mesma cena, mesmo estado do console e mesma janela; pareamento só foi dado em texto.
- Unidade do `rtt` enviado (H6) e contagem de paridade pelo chiaki (`video.c` não lido).

## Rollback

Configurar a flag local do console como `false`; ela é lida para uma nova sessão.
Reverter o PR para retirar a implementação. Não há migração nem mudança de banco.
O executor não altera `agent/config.json`, não reinicia serviços e não executa
sessões físicas. Qualquer reinício necessário cabe ao coordenador com o owner,
sem jogador ou sessão ativa. `bwKbpsSent`, `RP-StartBitrate`, adaptiveStreamMode e
FEC permanecem como antes.

## Protocolo A/B — pendente do coordenador e owner

Bancada PS5 livre, mesma conta, jogo/cena, save, câmera girando desde o primeiro
quadro, 1080p30 very_high, rede cabeada e mesmos diagnósticos. Arquivar logs antes
de cada rodada. Registrar aquecimento separadamente se o console estiver frio.
Alinhar pelo primeiro quadro e marcar o início do giro de câmera.

Ordem obrigatória: **A,B,A,B,A,B**, A=flag false, B=flag true; três repetições por
braço, sessões de pelo menos 120 s para cobrir também a comparação de 60–120 s.
Antes de B, validar o teste offline do GMAC. Medir em cada sessão:

- t80: primeiro instante com origem >= 8 Mbps; t10: primeiro com >= 10 Mbps;
  bitrate de origem por segundo nos primeiros 30 s e médias dos primeiros 10/20 s.
- au_incomplete/min, FEC attempts/recovered/failed/insufficient_parity e IDR
  pedidos/min (`Sending Corrupt Frame Notification`).
- Rajada máxima RTP por 20 ms, RTT, fps por segundo, reconfigurações do encoder,
  congestion_sent_n/received_sum/lost_sum e quedas de sessão.
- Captura da qualidade dos primeiros 10 s, inspeção visual e VMAF/SSIM se disponível.

Aceite para eventual ativação futura, sempre com aprovação do owner: mediana
t80 de B <= 6 s e pelo menos 40% menor que A; média inicial de 10 s >= 7 Mbps;
au_incomplete/min, fec_failed e reconfigurações não aumentam; origem de B em
60–120 s não fica mais de 10% abaixo de A, com fps iguais; zero quedas e zero
erros GMAC/struct.error em 6/6 sessões. Se falhar, manter desligada e investigar
H3/H5/H8. Sem melhora de t80, com MAC correto e sem erros, o relatório orienta
tratar H1 como refutada; os dados físicos devem sustentar essa conclusão.

## Validação offline do PR

No worktree E4, Python 3.11 isolado, sem serviços ou hardware:

```text
python -m pytest tests/test_e4_congestion.py tests/test_bug0068_connection.py tests/test_f0b_telemetry.py tests/test_fec.py tests/test_video_diagnostics.py -q --tb=short
156 passed, 9 skipped
```

Os nove skips são a referência opcional libJerasure indisponível no Windows;
o CI existente exige essa referência no Linux. O teste novo de GMAC usa chave
`000102030405060708090a0b0c0d0e0f`, nonce `000102030405060708090a0b`, buffer
`050000123400020000000000000000` e tag de referência `748bc845` (dados artificiais).
Os testes de GMAC, clamp e perda por paridade falham contra a base anterior.

`tests/test_perf_diagnostics.py`: 37 aprovados e duas falhas locais reproduzidas
também no código base (`test_receiver_existing_stream_callback_records_source`,
linha 300, e `test_network_stats_use_only_numeric_counters`, linha 355).
Ambas fazem leituras imediatas de tempo neste ambiente Windows/Python 3.11.
São falhas locais do Windows, não evidência de falha do experimento físico.
Não foram alterados testes existentes nem o coletor fora do escopo E4 para
contornar essas falhas. O teste novo verifica os campos CONGESTION e seus deltas
no `perf_summary` com relógio controlado; o CI é a validação das suites completas.

Após a revisão, sete falhas do CI original foram reproduzidas nos arquivos
`test_card317_psn_reservation.py`, `test_lan_psn_account.py`,
`test_refusal_platform.py` e `test_identity_c1.py`: o PR atribuía a flag ao receptor
falso (`None` ou `object()`) mesmo desligada. A atribuição agora só ocorre com
`getattr(link, 'ps5_congestion_feedback', False) is True`; nenhum teste existente
precisou mudar. As novas regressões também verificam ausência do lock e da
varredura extra com flag off, FEC recuperado sem perda e sem kill switch, ciclo
schedule → send → reschedule sem substituir `_schedule_congestion` e fechamento
durante o envio sem exceção ou reagendamento.

Validação após as correções da revisão (mesmo ambiente isolado):

```text
python -m pytest tests/test_e4_congestion.py tests/test_bug0068_connection.py tests/test_f0b_telemetry.py tests/test_fec.py tests/test_video_diagnostics.py tests/test_card317_psn_reservation.py tests/test_lan_psn_account.py tests/test_refusal_platform.py tests/test_identity_c1.py -q --tb=short
242 passed, 9 skipped
```

Antes da correção, os quatro arquivos da regressão do CI tiveram 7 falhas e 73
aprovações; depois passaram sem alteração. Os testes novos de caminho off e FEC
recuperado também falharam contra o commit anterior `40d55eaa` e passaram após a
correção. O teste de fechamento inclui envio realmente em andamento no executor,
com sincronização por eventos entre as threads e o loop de sessão.
