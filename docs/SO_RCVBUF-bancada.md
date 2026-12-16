# SO_RCVBUF — travadinha a cada 10 s

Hipótese ainda não comprovada: IDR do PS5 em rajada excede a fila UDP do
Windows. Notificações de quadro corrompido e AU incompleta não distinguem
perda na rede, descarte no host e atraso de processamento. O contador existente
`rtp_burst_max_bytes_20ms` mede **saída WebRTC**, não a rajada UDP PS5→PC;
compará-lo ajuda na correlação, mas não comprova overflow de entrada.

## Medir antes de mudar

Com `video_diagnostics_enabled=true`, inclusive com a nova flag desligada,
`video_diagnostics.udp_host` registra diferenças entre leituras do IP Helper
`GetUdpStatistics` no início/fim das janelas usuais de aproximadamente 10 s:
`in_datagrams_delta`, `in_errors_delta`, `no_ports_delta` e os instantes
monotônicos `window_start_s`/`window_end_s`. A primeira leitura estabelece a
base; falha descarta a base e exige nova leitura antes de calcular diferenças.
`status=unavailable`, `baseline` ou `counter_reset_or_wrap` deixa os deltas
nulos; zero significa duas leituras válidas sem incremento. Contadores de
32 bits que diminuem invalidam uma janela, sem inferir wrap versus reset.

São contadores **globais IPv4 do host**, incluindo outros sockets e sessões.
`InErrors` agrega causas; não permite atribuir descarte ao socket de vídeo nem
à falta de buffer. `socket_drops` e `rcvbuf_errors` permanecem nulos, pois essa
API não expõe tais medições. Não confundir nulo com zero. Em outros sistemas
ou falha da API, a sessão continua e a medição fica indisponível.
Não há subprocesso, dependência nova, privilégio adicional ou hook por pacote:
uma chamada nativa por snapshot e uma leitura inicial. O coletor de performance
exporta o mesmo campo somente quando o diagnóstico de vídeo está habilitado.

Referências: [GetUdpStatistics](https://learn.microsoft.com/en-us/windows/win32/api/iphlpapi/nf-iphlpapi-getudpstatistics)
e [MIB_UDPSTATS](https://learn.microsoft.com/en-us/windows/win32/api/udpmib/ns-udpmib-mib_udpstats).

## Opção local e rollback

Exemplo ilustrativo, **não aplicado** a nenhuma configuração real:

```json
{"consoles":{"UUID-DO-CONSOLE":{"socket_rcvbuf_bytes":2097152}}}
```

`resolve_console_flag` resolve UUID > identificador de transporte > nome
confirmado como único, mantendo as flags booleanas existentes. A oferta não
habilita a opção. Ausência/0 não altera o socket; inteiro estrito na faixa
262144..8388608 solicita o buffer. Valor inválido é ignorado e não permite
fallback para um alias menos específico. Booleanos, strings e floats são inválidos.
Valor inválido gera WARNING contendo somente `socket_rcvbuf_bytes`, sem valor
recebido, identificador ou nome de console. Ausência e inteiro 0 não geram aviso.
Receivers sem a capacidade opcional (inclusive ausentes) seguem o caminho
legado sem atribuição de atributo; o receiver de mídia declara a opção com padrão 0.

Só afeta o stream de mídia PS5; PS4 e stream de teste ficam intactos. Nos
caminhos síncrono, assíncrono e PSN negociado, aplica `SO_RCVBUF` antes do
envio inicial. Registra `socket_rcvbuf aplicado=<bool> pedido=<n> efetivo=<n>`;
o sistema pode escolher valor diferente do pedido. `aplicado` significa que
setsockopt retornou com sucesso; efetivo nulo significa leitura indisponível.
Falha em setar/ler gera aviso fixo e continua a sessão. Com opção desligada,
não chama setsockopt/getsockopt nem gera esse evento.

Rollback: remover a chave ou definir 0 e abrir nova sessão pelo fluxo autorizado.
Não modifica sessão já conectada. Nenhuma alteração em `agent/config.json`,
pacer, encoder, CONGESTION, ladder, banco ou serviços.

## A/B físico — pendente ao coordenador/owner

1. Antes de aumentar o buffer, colher três sessões novas com flag off e
   diagnóstico de vídeo ligado. Manter mesma cena, rota cabeada, 1080p30,
   teto 10000, demais flags e duração (ao menos 60 s úteis por sessão).
2. Repetir três sessões com 2097152 (2 MiB) e três com 4194304 (4 MiB),
   verificando pedido/efetivo no log de cada conexão. Não mudar outra variável.
3. Por janela de 10 s, comparar quantidade e cadência de `Sending Corrupt
   Frame Notification`, `au_incomplete`, `udp_host.in_errors_delta`,
   `in_datagrams_delta` e rajada máxima RTP/20 ms; registrar também os
   instantes dos engasgos percebidos. Não somar os mesmos contadores globais
   de sessões simultâneas. Registrar outros consumidores UDP no host.
4. Menos erros e notificações, repetidamente, com buffers maiores reforça a
   hipótese; não a prova. Erros globais zero não excluem perda em outro ponto.
   Rajada RTP de saída não mede IDR UDP de entrada. Se a hipótese permanecer
   incerta, capturas/ETW exigem investigação separada e autorizada.

## Evidência offline do autor

Testes novos: resolução, faixa/tipos, isolamento PS4/teste, flag off, aplicação
antes do envio nos três caminhos, readback divergente, falhas não fatais,
ABI Windows, deltas/indisponibilidade/reset e isolamento pelo diagnóstico.
O teste da funcionalidade antes da implementação teve 20 falhas e 5 acertos.
Nenhuma sessão física, reinício ou A/B foi executado pelo autor.

Leitura real somente do host, antes de habilitar a opção: janela monotônica
50813,406..50823,406 s (10 s), `in_datagrams_delta=41`,
`in_errors_delta=0`, `no_ports_delta=0`, `status=ok`. Não havia stream
de teste iniciado pelo autor; a amostra valida a API, não a hipótese da bancada.

No Python 3.11/Windows local, a suíte afetada teve 202 acertos e três falhas
em `test_perf_diagnostics.py` (age igual a zero, bitrate sem tempo decorrido,
taxa de rede sem intervalo). Os mesmos três testes falham no código original
`5ce549a3`, extraído isoladamente em `output/rcvbuf-baseline`; não foram
alterados. A validação Linux fica registrada pelo CI do PR.

Comando adicional de regressão local (`PYTHONPATH=agent`, Python 3.11):

```powershell
python -m pytest -q agent/tests/test_socket_rcvbuf.py agent/tests/test_udp_host_diagnostics.py agent/tests/test_webrtc.py agent/tests/test_f0_telemetry.py agent/tests/test_f0b_telemetry.py agent/tests/test_session_reopen.py agent/tests/test_video_diagnostics.py agent/tests/test_e4_congestion.py agent/tests/test_bug0068_psn_transport.py agent/tests/test_f21_fast_ramp.py --tb=short
```

Resultado: **215 passaram**, incluindo 30 novos; `git diff --check` limpo.
O diff adiciona coletor host/testes/documentação e conecta a opção local ao
receiver/socket, sem alterar o recebimento ou tratamento de cada pacote.

### Ajuste de compatibilidade após CI do PR 480

O head inicial `8b4fc71` reproduziu sete falhas nos arquivos
`test_card317_psn_reservation.py`, `test_identity_c1.py`,
`test_lan_psn_account.py` e `test_refusal_platform.py`: a atribuição incondicional
no receiver ausente/restrito encobria o erro original de conexão e sua política
de repetição. A guarda de capacidade restaura esse comportamento sem mudar
os testes existentes. Os quatro arquivos mais `test_socket_rcvbuf.py` e
`test_udp_host_diagnostics.py` passaram (130 testes); diagnóstico de vídeo,
E4, F0b, transporte PSN e F2.1 passaram também (166 testes), no Python 3.11
local com `PYTHONPATH=backend;agent`. Novos testes cobrem receivers sem
capacidade, receiver real e WARNING restrito à chave para valores inválidos.
