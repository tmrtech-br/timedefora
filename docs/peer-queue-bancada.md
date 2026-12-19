# Fila UDP PSN/PS5: opção local e A/B

Os logs A1 de 16/12/2026 mostraram descarte na antiga fila Python de 128 datagramas
(`rcv-a1.log:559,593`), mesmo com InErrors do Windows em zero. O descarte
na aplicação é comprovado; o gatilho de 10 s e a influência da coleta ainda
precisam de correlação. O tamanho da rajada RTP WebRTC não mede a entrada PS5.

## Padrão e configuração local

Exemplo ilustrativo: `{"consoles":{"UUID":{"peer_queue_size":1024}}}`.
Somente inteiro estrito 128..8192. Ausência/0 usa o padrão de 4096; inválido usa
4096 e emite WARNING contendo apenas `peer_queue_size`, sem valor/identidade.
UUID prevalece sobre identificador e nome confirmado único; valor inválido no
UUID não permite fallback. Booleanos, strings, floats e null são inválidos.
Entrada explícita 128 também é opt-in e gera o log de aplicação.

O padrão global é 4096 datagramas para todo `StunClient` sem opção explícita,
inclusive na negociação e no controle PSN; caminhos PS4 e LAN que usam esse
cliente também recebem o novo padrão. Uma fila cheia pode ocupar aproximadamente
7 MB, dependendo do tamanho dos datagramas e da sobrecarga de objetos, e acumular
cerca de 1,5 a 4,5 segundos de dados a 30 a 10 Mbps antes de descartar. O override por console passa do
link ao receiver e à criação dos caminhos UDP de **mídia PSN/PS5**, inclusive
redes alternativas; ele não altera os demais caminhos. Cada dispatcher configurado
registra uma vez
`peer_queue aplicado pedido=<n>`; tentativas/redes distintas podem gerar mais
de uma linha por abertura. Não muda SO_RCVBUF, remontagem, FEC, IDR ou bitrate.
Fila cheia continua descartando o datagrama mais antigo.

Para voltar a 128 na mídia PSN/PS5, configure explicitamente `peer_queue_size: 128` e abra outra sessão pelo fluxo autorizado. Remover a chave ou definir 0 restaura o padrão de 4096.
Não muda fila de sessão já conectada. O agente lê a configuração ao iniciar;
editar o arquivo não recarrega o processo. Este trabalho não reiniciou serviços.

## Medição, somente com video_diagnostics_enabled

Mesmo com a opção de tamanho off, `video_diagnostics.peer_queue` mostra a cada
snapshot usual de aproximadamente 10 s:

- `capacity`: limite de datagramas do dispatcher de mídia selecionado;
- `depth_max`: maior profundidade desde a leitura anterior; a próxima janela
  começa com a profundidade ainda pendente, sem zerar artificialmente a fila;
- `dropped_total`: contador acumulado daquele dispatcher desde sua criação;
- `dropped_delta`: diferença desde a leitura anterior, incluindo todos os
  descartes, independentemente dos avisos amostrados em 1/100/1000;
- `status=ok`; se contador diminuir, `counter_reset_or_wrap` com delta nulo
  e nova base. Inteiros Python não dão wrap em 32/64 bits. Ausência do campo
  indica caminho/observador sem medição, não zero.

O primeiro delta inclui atividade desde a criação da fila, inclusive negociação
de mídia. Profundidade/deltas são obtidos atomicamente em relação às inserções;
não há payload, endereço, clock ou logging novo por pacote. Somente medição
habilitada usa lock/contabiliza profundidade. A configuração ausente usa o limite padrão e preserva a política de descarte; o diagnóstico off não instala esses contadores.

`collector_snapshot_ms` mede a coleta até o snapshot; no coletor de performance
inclui leituras de processo/host anteriores ao snapshot. `collector_serialization_ms`
mede uma passagem JSON do diagnóstico completo (do resumo no caminho sem
performance), excluindo logging/IO. O valor é anexado ao JSON sem serializar
novamente o corpo para medir a si mesmo. `collector_previous_summary_serialization_ms`
mede a serialização externa de `perf_summary` da **janela anterior**, pois o
resultado só existe depois de produzir essa linha; primeira amostra nula.
Esses campos não medem duração da escrita em disco nem provam bloqueio do loop.

## A/B físico pendente ao coordenador/owner

Executar sequencialmente três sessões por condição 128, 1024 e 4096, com
60–90 s úteis cada. Mesma cena GTA VI, 1080p30, teto 10000, rota cabeada,
flags e demais consumidores do host; não alterar mais de uma variável.
Confirmar log de aplicação, capacidade medida e configuração carregada.
Por janela comparar delta de descarte, profundidade máxima, AU incompleta,
notificações corruptas, intervalos entre frames e engasgos marcados pelo owner.
Correlacionar snapshot/serialização por tempo monotônico (a duração externa
é da janela anterior), sem confundir pico de saída WebRTC com entrada.

Menos descartes com fila maior, repetidamente, reforça a limitação de capacidade;
avaliar também aumento de latência/residência: mais buffer pode guardar atraso.
Picos que acompanhem o coletor motivam investigação separada da disputa por
GIL/locks. Não alterar tolerância de AU nem deduplicação de IDR antes deste A/B.

## Evidência offline

Antes da implementação: `test_peer_queue.py` teve 23 falhas e 1 acerto.
Testes novos cobrem tipos/faixa, precedência, default, aplicação no dispatcher,
propagação por rede/receiver/mídia, diagnóstico off, todos os descartes,
contador acima de 2³²/reset, limpeza e custo de serialização com relógio sintético.
Sem console físico ou sockets reais nos testes novos.

No Python 3.11/Windows, dois testes de performance preexistentes falharam por
intervalo monotônico nulo (`test_receiver_existing_stream_callback_records_source`
e `test_network_stats_use_only_numeric_counters`). Ambos reproduzidos em
`origin/main` 3fbda9bf extraído isoladamente em `output/peer-queue-baseline`;
nenhum teste original foi alterado ou afrouxado. CI Linux deve ser consultado.
