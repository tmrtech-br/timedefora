# F0b — Lacunas de telemetria do baseline

Base: `origin/main` em `eae4530a8f463d43f3f26e15a43c313357d20e07`.
Instrumentação offline, sem mudar flags reais, pacote de controle, negociação,
bitrate, resolução, cadência de envio ou relógio de uma sessão já aberta.

## Campos e coleta

- `controls_robust aplicado=true|false`: uma linha INFO por sessão com canal de
  controles, incluindo flag desligada. Reconexão da mesma sessão no mesmo link
  não repete a linha; não imprime identificador de sessão ou console.
- Controles e relógio usam os mesmos candidatos da qualidade de vídeo: UUID da
  URL, `console_identifier`, `console_name`. Em cada grupo, target, settings e
  corpo, nessa ordem. Cada opção é resolvida separadamente. `false` explícito
  vence aliases inferiores, entrada sem aquela opção não os oculta e ausência
  retorna `false`. Nome exige `console_name_unique: true` no mesmo metadado do
  backend; não é dado da oferta SDP. Configuração por UUID mantém prioridade.
- O receiver escreve chegadas, keyframes, formato e produção no observador atual,
  inclusive quando performance substitui o coletor de vídeo. Sem coletor, mantém
  o decode original. O fechamento restaura o observador anterior. Cada AU é
  contada uma vez; o tamanho comprimido do quadro-chave vem do decoder.
- Ambos os ramos emitem `video_diagnostics` em janelas de aproximadamente 10 s,
  com `source_bitrate_bps`, `source_fps`, `source_keyframe_mean_bytes`,
  `source_p_mean_bytes` e `source_per_second` (bins de 1 s com bytes, frames,
  key_bytes, key_frames e max_au_bytes). Segundos sem chegadas não geram bins;
  uma janela sem quadros usa `null` nas taxas, não zero inventado. No ramo de
  performance, o log e `video_diagnostics_json` do CSV/perf_summary compartilham
  exatamente o mesmo snapshot: não há segundo consumidor drenando contadores.
  Há também o snapshot final já existente no fechamento do coletor performance.
- `event=ps5.pedido` usa logger dedicado `consoleagent.ps5_request`: campos
  numéricos e codec fixo permanecem visíveis no PSN. Logs de transporte, chaves,
  payloads e identidade continuam sujeitos à proteção existente. Não há exceção
  por texto nem liberação de logs da biblioteca.

## Intervalos de controle

`console_send_interval` passa a medir apenas diferenças entre estados novos de
até 100 ms. Lacunas acima de 100 ms vão integralmente a `console_idle_interval`;
keepalives continuam em `console_keepalive_interval`. O primeiro estado inicia
uma sequência, sem amostra artificial. Todas as métricas mantêm buffers limitados
e resumos de 10 s. Isso separa pausas de vários segundos da cadência ativa sem
alterar o envio. Uma lacuna pode ser ociosidade do jogador ou atraso real: o limiar
é uma classificação observacional, não prova de ausência de falha; investigar
`console_idle_interval` junto com recebimento/trace quando houver suspeita de stall.

## Janela de control_trace

`control_trace_seconds` local: inteiro entre 1 e 600, padrão 120. Só é aplicado
quando `control_trace_enabled` está ligado; não altera configuração real.
O caminho por ambiente aceita `CONTROL_TRACE_SECONDS` com os mesmos limites;
valor inválido desabilita a coleta opcional sem impedir a sessão. O opt-in explícito
`CONTROL_TRACE_ENABLED=true` continua obrigatório. O orçamento total permanece
8 MiB e o buffer não cresce com a janela: ao encher, contabiliza descartes e não
bloqueia entrada/envio. Portanto 600 s é prazo máximo, não promessa de captura
integral sob qualquer taxa. Não exporta conteúdo de pacotes ou identificadores.

## Validação e limites

`agent/tests/test_f0b_telemetry.py` cobre aliases e precedência, false explícito,
nome ambíguo, janelas e memória, chegadas/keyframes com e sem performance,
restauração do observador, snapshot único compartilhado pelo log/CSV, log único
de controles após reconexão e pedido PSN visível sem handshake/payload.

Reprodução com `links.py` e `stream_packets.py` originais carregados da base:
2 falhas nos testes novos (keyframe ausente em performance e pedido PSN omitido),
1 caso sem performance aprovado. Arquivos restaurados após a reprodução.

Com Python 3.11.9 e `PYTHONPATH=agent;backend`, 195 testes passaram no grupo F0b,
F0, video_diagnostics, control_trace, input_timing, F1.1, F1.2, logs nativos PS5,
qualidade e media_performance. A suíte nova F0b contém 30 casos.

A suíte existente `test_perf_diagnostics.py` tem limitações de temporização neste
Windows: três falhas na execução modificada (controle interno >=20 ms, taxa de
origem imediatamente após callback e deltas imediatos de rede); a execução dos
módulos originais da base reproduziu as três e mais `TimedQueue.age() > 0`.
Resultados originais: 35 passaram/4 falharam; modificado: 36 passaram/3 falharam.
Nenhuma dessas asserções foi removida ou afrouxada. CI Linux deve validar a suíte.
Os testes existentes ajustados mantêm asserções e passam a usar o logger dedicado,
a fronteira de 601 s e intervalos ativos de 10 ms, conforme os novos contratos.

Não houve sessão física, teste em produção, reinício, alteração de config real,
instalação em ambiente compartilhado ou regressivo centralizado.
Arquivos de integração necessários além dos pontos do card: `config.py`,
`input_timing.py`, `links.py`, `perf_diagnostics.py`, `video_quality.py` e
`pyremoteplay/control_trace.py`. Não houve alteração na proteção PSN.

## Rollback

Reverter este PR inteiro pelo fluxo do coordenador (`git revert` do merge).
Não há migração nem mudança persistente de configuração. A aplicação operacional
segue a autorização do owner, sem reiniciar serviços durante sessões ativas.
