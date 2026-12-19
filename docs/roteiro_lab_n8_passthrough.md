# N8 / card 372 — laboratório de 17/12/2026

Preparado em 16/12, base `e979621e6abedd54c2bbc77bc38ded0dd1a851d2`.
Somente preparação e testes offline: nenhuma sessão, restart, config real, produção ou banco alterado.
Identidade confirmada pelo coordenador em `msg_46b4834b9100`: **PS5-TDF-0001**, UUID **b7e8c16a-5f12-4ada-91eb-987c761c9c5f**.
Os UUIDs de relatórios antigos não são o alvo desta bancada.

## Decisão técnica e cinco gatilhos

O código anterior não permite B nas condições pedidas apenas com configuração.
`QualityExperiment.ceiling()` limita 720p30 a 6000; `WebRtcHub.answer()` compara esse teto com fonte fixa 10000/15000; `stream_options()` força 1080p30 `very_high` (15000), ignorando bitrate cadastrado/painel. Elevar somente o painel ou `max_kbps` não resolve 720p30; elevar ambos a 15000 em 1080p viola o experimento de 10000. `source_resolution="720p"` é inválido: usar `inherit` e a flag N8 para selecionar 720p30 independentemente das flags globais.

| Gatilho | Chrome desktop, 720p30/1080p30, painel 10000 | Configuração / decisão |
|---|---|---|
| P1: teto abaixo do pedido da fonte | Garantido no modo qualidade antigo: 6000<10000 / 10000<15000. | Necessita código. PR N8 cria `consoles.<chave>.n8_passthrough_lab_enabled`, default off, fonte `high`=10000 nos dois tamanhos e teto da sessão até 10000, ainda limitado pelo painel. |
| P2: perfil exato e nível | Condicional ao SPS real; Main até L4.0 passa se Chrome negociar Main L4.0. Fonte diferente pode cair. | `profile="main"`; conferir `perfil_nivel`, `sem_profile`, `codec_negociado`. Não relaxar compatibilidade nem fingir que High é Main. Não há flag que torne um SPS incompatível seguro. Só propor outro PR após evidência real. |
| P3: oferta incompatível | Chrome desktop já negociou `4d0028` nos arquivos, mas não garante esta sessão. | Manter `mobile_capacity_fallback=true`; Chrome atualizado, aceleração e mesma oferta nos dois braços. Não editar SDP. Falha de oferta deve voltar ao caminho conservador existente. |
| P4: banda insuficiente | Possível mesmo com teto=fonte: fonte VBR pode exceder 10 Mbps e REMB pode começar baixo. | Global `video_h264_passthrough_tolerant_enabled=true`, `video_h264_passthrough_low_seconds=3.0`. Troca quedas curtas por espera/recuperação existente; não elimina dano ou banda persistentemente baixa. `fast_start/fast_ramp` regulam NVENC, não a fonte do repasse. |
| P5: primeiro IDR+SPS+PPS não chega em 2 s | Possível, não garantido nos logs atuais. | Não existe ajuste de prazo por config. Não alterar agora; se ocorrer, registrar `prazo` e pedir decisão sobre PR separado default-off para IDR inicial/prazo. Tolerante não recupera fallback definitivo sem causa recuperável. |

Pré-condição adicional: buffer codificado disponível (`encoded_video_track`, codec H.264). Com experimento `enabled=true, mode="passthrough"`, `server.py` já liga o buffer; **não precisa ligar `experimental_h264_passthrough` globalmente**. Deixá-la `false` mantém isolamento do legado e de outros consoles. A flag tolerante atual é global: por isso o laboratório exige um único console/peer e nenhuma outra sessão.

PR autorizado pelo coordenador: fonte 10000 significa **pedido nominal** `Quality.HIGH`, não bitrate CBR garantido pelo PS5. O código preserva a retentativa conservadora 720p/medium se o PS5 recusar high; uma retentativa dessas invalida a rodada como comparação de resolução/bitrate, embora a sessão continue segura. Não mudar os limites de perfil, REMB, dano, IDR ou recuperação.

## Baseline aceito e comparação controlada

A0 é o estado atual aceito: NVENC 1080p30, `video_quality_experiment.enabled=true`, `fast_start=true`, `stable_fps=true`, `max_kbps=10000`, `fast_ramp=true`, `host_sampling=false`, `mobile_capacity_fallback=true`, fila 4096, diagnostics off. Fonte anterior pede 15000, embora tenha produzido perto de 10000 em certas cenas. A0 permanece idêntico com flag N8 ausente/off.

**A de laboratório** usa a mesma flag N8 de B para pedir a mesma fonte nominal de 10000 e o mesmo teto em ambas as resoluções. O único campo que varia dentro de cada par é `mode=encode` versus `mode=passthrough`. Comparar A0 diretamente com B confundiria pedido de fonte com encoder. A0 é referência/rollback, não uma das 12 rodadas balanceadas. Não afirmar ganho em relação ao A0 sem uma comparação adicional controlada.

**A0 ≠ A-lab:** em 720p30 o A-lab também permite teto NVENC de 10000, inclusive quando B cai de passthrough para NVENC; A0 preserva o limite anterior de 6000 nesse tamanho. O teto continua limitado pelo painel, REMB e `session_ceiling`. Todas as comparações pareadas abaixo usam **A-lab**, nunca A0. O laboratório é exclusivo de Chrome desktop; com `mobile_capacity` ativo não se aplica o teto N8 e permanece a política segura existente de capacidade/qualidade.

## Configuração exata, somente para aplicação futura pelo owner/coordenador

Depois de revisão independente, CI e instalação autorizada do PR pelo coordenador. **Não aplicar flags desconhecidas ao agente antigo nem iniciar testes antes da publicação confirmada.** Este documento não autoriza restart pelo executor.

Chaves por console, em `consoles`: `"b7e8c16a-5f12-4ada-91eb-987c761c9c5f"` e `"PS5-TDF-0001"`. Aplicar os mesmos valores a ambas, preservando todas as outras chaves e credenciais. Regra #379: UUID > identificador > nome único confirmado. UUID off + nome on continua off. Um nome ambíguo não ativa a flag. Não criar terceiro alias opaco; não remover entradas de consoles.

Antes de CADA edição, com todas as sessões encerradas, o owner/coordenador cria backup local restrito (contém credenciais; não anexar nem imprimir):

```powershell
$cfgN8 = 'E:\LocadoraOnline\locaplay\agent\config.json'
$backupN8 = "$cfgN8.bak-antes-n8-$(Get-Date -Format yyyyMMdd-HHmmss-fff)"
Copy-Item -LiteralPath $cfgN8 -Destination $backupN8 -ErrorAction Stop
if (!(Test-Path -LiteralPath $backupN8)) { throw 'Backup não confirmado; parar' }
```

Guardar o caminho do primeiro backup como baseline A0. Não usar `Get-Content`/dump do config em mensagens. As alterações abaixo são **merge de propriedades**, não substituição do config completo nem do objeto de qualidade completo. Preservar `preset`, AQ, VBV, piso, estabilização, janela de rampa e demais valores já existentes.

Em **cada uma das duas entradas por console**, para todas as rodadas A/B:

```json
"peer_queue_size": 4096,
"ps5_congestion_feedback": false,
"n8_passthrough_lab_enabled": true
```

Em `video_quality_experiment` **de cada uma das duas entradas**, manter exatamente:

```json
"enabled": true,
"profile": "main",
"max_kbps": 10000,
"fast_start": true,
"stable_fps": true,
"fast_ramp": true,
"host_sampling": false,
"mobile_capacity_fallback": true
```

Campos que selecionam o cenário, ainda dentro de `video_quality_experiment`:

| Cenário | Linhas exatas |
|---|---|
| A720 (NVENC) | `"source_resolution": "inherit", "mode": "encode"` |
| B720 (repasse) | `"source_resolution": "inherit", "mode": "passthrough"` |
| A1080 (NVENC) | `"source_resolution": "1080p", "mode": "encode"` |
| B1080 (repasse) | `"source_resolution": "1080p", "mode": "passthrough"` |

Raiz do config, igual para **todos** os braços (não colocar estas opções dentro do console):

```json
"experimental_h264_passthrough": false,
"video_h264_passthrough_tolerant_enabled": true,
"video_h264_passthrough_low_seconds": 3.0,
"video_diagnostics_enabled": false,
"control_trace_enabled": false
```

`ps5_psn_1080p_enabled`, `ps5_psn_fps60_enabled` e `ps5_psn_720p_high_enabled` globais ficam preservados: N8 seleciona resolução, 30 FPS e high no link do console escolhido. Não mudar `socket_rcvbuf_bytes`, FEC, CTR, autenticação ou controles. Painel: manter `player_video_max_kbps=10000`; confirmar teto efetivo no log `quality_experiment_teto_sessao teto_kbps=10000`. Para uma fonte recusada/negociada em outra resolução, parar a rodada em vez de aceitar resultado nominal.

Config é carregada no início do agente; o coordenador deve confirmar o mecanismo de aplicação e, se necessário, autorizar/aplicar restart **somente sem sessões**. Abrir uma nova sessão sozinha não deve ser tratado como garantia de recarga. Nenhum restart é executado por este roteiro automaticamente.

Rollback: encerrar sessão, avisar o coordenador; fazer novo backup do estado de laboratório; restaurar **o primeiro backup A0** com `Copy-Item -LiteralPath <primeiro-backup> -Destination $cfgN8`, localmente sem exibir conteúdo. Coordenador aplica a configuração sem sessões. Isso restaura flags globais e todos os campos exatamente. Alternativa manual emergencial: N8 false/ausente nas duas entradas, modo encode, source_resolution 1080p, valores A0 acima e flags globais originais do backup. Desligar somente `experimental_h264_passthrough` não reverte um experimento local em modo passthrough.

## Execução pelo owner (cerca de 2 h de coleta + transições)

1. Avisar: “Pronto para N8; PS5-TDF-0001, PC Chrome desktop, sem outras sessões”. Coordenador confirma build/CI, identidade, flags, backups e disponibilidade do host. Owner não altera cadastro de identidade. Não fazer testes de carga, download, emulação de rede ou instalar jogos durante a bancada.
2. Usar o mesmo PC, Chrome, versão, monitor/refresh, tamanho do player, áudio e rota em todas as rodadas; fechar apps pesados. Abrir `chrome://webrtc-internals` antes do player e mantê-lo aberto. Abrir painel habitual LocaPlay, localizar PS5-TDF-0001, mas **não clicar Jogar ainda**. Preferir rota direta habitual; anotar qualquer TURN/Wi-Fi/rota diferente e invalidar o par se mudar.
3. Em cada rodada, recarregar a página para limpar a captura anterior. Antes de abrir o player, DevTools > Sources > Snippets > New snippet; colar `E:\LocadoraOnline\bancada\n8-passthrough\n8_browser.js` e executar. Depois abrir uma única sessão. O coletor observa PCs criados após sua instalação: se não capturar, recarregar a página, instalar antes de Jogar e repetir, sem atribuir zeros a dados ausentes. Se o aplicativo guardar referência anterior ao construtor, usar export de webrtc-internals e manter análise manual pendente.
4. Preparar a mesma cena salva. Sugestão dinâmica: **replay já disponível de corrida** (ex.: Gran Turismo), mesmo replay, câmera fixa, pista, horário, clima e ponto inicial. Não comprar/instalar nada. Alternativa em jogo já instalado: mesmo save em área sem NPCs/eventos aleatórios, rotação contínua de câmera a velocidade fixa; anotar que é menos reprodutível. Cena estática: câmera parada olhando parede/texturas/vegetação do mesmo save; sem menu/pausa que mude a renderização. Owner confirma qual opção existe antes da primeira rodada.
5. Cada rodada: iniciar coleta com `n8Capture.start()` assim que conectar; anotar horário local com segundos, esperar 30 s fixos de aquecimento, voltar ao ponto inicial, marcar **T0** e avisar “A720-r1 começou HH:MM:SS”. Por 0–2 min: estática; 2–10 min: replay/ação dinâmica idêntica. Fazer a mudança em T+120 s em todas as rodadas. Registrar a janela completa [T0,T0+600s] e o aquecimento separado. Não excluir quedas do começo do período medido. Capturar a inicialização permite conhecer o modo no T0.
6. Em T+600 s avisar “terminou HH:MM:SS; travadinhas em ...”; executar `await n8Capture.stop("A720-r1")` trocando o rótulo. Guardar CSV e o resumo retornado. Exportar o dump de webrtc-internals localmente (pode conter IP/SDP: não publicar bruto). Encerrar a sessão pelo painel e avisar “sessão encerrada; pode preparar próxima”. Nunca editar config com sessão ativa. Não reiniciar o console.
7. Coordenador arquiva os logs imediatamente em uma pasta exclusiva por rodada antes de rotação e registra build, configuração sem segredos, rota, horários, cenário, resolução real, perfil, erros/fallback e observações do owner. Para CPU com diagnostics off, o owner pode abrir um PowerShell e executar o coletor existente: `& E:\LocadoraOnline\bancada\baseline-2026-12-16\agente-recursos.ps1 -Nome N8-A720-r1 -Minutos 12 -Intervalo 10`. Não é benchmark nem inicia sessão; CPU em CSV é % da máquina, diferente de % de um núcleo lógico. Primeiro ponto sem delta é descartável.

Ordem balanceada (cada linha = 10 minutos medidos, além de aquecimento):

| Rodada | Cenário |
|---|---|
| 1 | A720-r1 |
| 2 | B720-r1 |
| 3 | B1080-r1 |
| 4 | A1080-r1 |
| 5 | B720-r2 |
| 6 | A720-r2 |
| 7 | A1080-r2 |
| 8 | B1080-r2 |
| 9 | A720-r3 |
| 10 | B720-r3 |
| 11 | B1080-r3 |
| 12 | A1080-r3 |

Três repetições de 10 min de cada cenário; AB/BA alternados e ordem de resolução invertida no segundo bloco. Fazer pausas iguais por par; anotar temperatura/ruído externo. Se B ficar definitivamente em NVENC, registrar como **falha da PoC**, não chamar de medição passthrough nem ficar repetindo sessões sem decisão. Se ocorrer tela preta, desconexão, travamento persistente ou problema com outros usuários: encerrar, avisar imediatamente e voltar ao backup.

## Medidas e critério de aceite

Agente já registra: `video_metrics` a cada ~10 s (`fps_enviado`, `fps_recebido`=entrada **no agente**, bitrate saída, jitter/perda informados por RTCP, RTT, encoder, IDRs forçados, espera/idade de origem). `h264_repasse` registra ativo, perfil/oferta, banda/prazo e causas. Os logs N8 de transição ficam disponíveis com diagnostics off quando N8 está ativo. `perf_summary`, quando a coleta de performance e `"perf_summary_enabled": true` estiverem habilitados, contém CPU em % de um núcleo lógico, histogramas `encode_wall`, e `video_diagnostics_json`; com vídeo diagnóstico ligado há taxa de origem, IDRs de origem, burst/fila/decode. **Não ligar vídeo diagnóstico no A/B principal**: ele está off no baseline aceito e foi investigado separadamente.

Lacunas e coleta sem código de produto novo:

- **Freezes reais e FPS recebido no Chrome:** CSV do snippet usa contadores getStats (`framesDecoded`, `freezeCount`, `jitterBufferDelay`, `jitterBufferEmittedCount`) a 1 Hz. Capturar 600 s completos, SSRC único, sem reset de contador; ausência de freezeCount é **não medido**, nunca zero. Microtravadas abaixo do limiar do Chrome precisam observação/vídeo, mesmo se freezeCount=0. Guardar também dump de webrtc-internals.
- **Tempo em passthrough:** integrar `ativo`/`volta_idr` e transições `dano`, `banda_persistente`, `fallback_definitivo`/`acao=recodificar`, usando logs desde a criação até o fim. Precisão do timestamp técnico é de ~1 s; para janela de 600 s há margem de erro nas fronteiras. `encoder=passthrough` amostrado não prova continuidade. Se houver lacunas ou modo desconhecido, aceite fica pendente. Analisador dá limite inferior; usar margem conservadora de 1 s por transição para aprovar >=570 s. Início em NVENC também conta.
- **Fonte e IDR de origem com diagnostics off:** pedido nominal high=10000 aparece em `ps5_psn_video`; isso não mede bitrate de H.264 recebido. Se `perf_summary.video_diagnostics_json` não tiver `source_bitrate_bps`, resultado será null. Sem código novo, coletar uma segunda passagem curta **simétrica A e B**, autorizada pelo owner, com `video_diagnostics_enabled=true`, para taxa/IDR/decode. Não misturar essa passagem com o teste principal nem afirmar mesma travadinha. Captura local de tráfego por ferramenta existente pode dar taxa bruta (inclui áudio/FEC), não H.264 puro.
- **encode_wall p50/p95:** agregação dos histogramas de performance existentes, não média de percentis. Se performance off, `video_metrics.encode_media_ms/encode_p95_ms` são outras métricas; p50/encode_wall fica ausente. Solicitar ao owner uma passagem diagnóstica simétrica com `performance_diagnostics_enabled=true` e `perf_summary_enabled=true`, sem ligar diagnóstico de controle. O resumo é desligado por padrão; um `config.json` existente com `perf_summary_enabled=true` explícito continua ligado. CPU principal usa coletor externo. Não interpretar ausência de encode no repasse como zero medido.
- **Ganho de latência medido:** RTT, encode_wall e idade da origem não são comando→imagem. Antes/depois das rodadas, em trecho separado, fazer >=20 ações visuais repetíveis em A e B por resolução; filmar botão/tecla e tela juntos em 240 fps (ou câmera disponível, registrar resolução temporal: 4,17 ms em 240 fps). Contar quadros comando→primeira alteração visível, comparar p50/p95 dos pares. Manter mesmo monitor/game mode e save. Não inferir ganho de 10–30 ms da estimativa do relatório C. JitterBufferDelay/framesDecoded dá espera média do buffer, não latência ponta a ponta.
- **GPU/VMAF:** não estão provados pela coleta atual. Para GPU usar ferramenta de observação já instalada, sem religar `host_sampling`; comparar NVENC/CPU em ambos os braços. VMAF exige referência temporalmente alinhada da mesma sequência e captura de saída, feita offline após a bancada; replay semelhante ou filmagem da tela não é referência H.264 exata. Sem referência, qualidade visual fica qualitativa/pendente, não VMAF inventado.

Aceite por resolução: **cada uma das três rodadas B** >=95% dos 600 s em passthrough (incluindo quedas; sem lacunas), delta freezeCount=0, e ganho comando→imagem medido sobre A pareado. O plano F1.5 exige ganho medido sem mínimo numérico; o relatório C sugere >=10 ms p50: apresentar ambos, não trocar a meta silenciosamente. Reportar VMAF/CPU/GPU e microtravadas como evidência adicional. Resultado sem câmera/contadores completos fica **QA pendente**, mesmo que a imagem pareça boa. Hardware/manual continua dependente do owner.

## Analisador e prova offline

`E:\LocadoraOnline\bancada\n8-passthrough\analisa_n8.py` estende o baseline com filtros de data/janela, snapshots por glob, deduplicação de rotação, histogramas, causas e ausentes explícitos. Fonte versionada: `tools/analisa_n8.py`. Para meia-noite, fim menor que início significa dia seguinte. Não juntar snapshots C1/C2/Q4096 em um glob: possuem sobreposição histórica; escolher uma família ou uma pasta por rodada. Janela deve ter uma sessão/console; eventos `h264_repasse` não têm identidade, portanto `--console` não os separa.

```powershell
& E:\LocadoraOnline\_envs\ridley-311\Scripts\python.exe E:\LocadoraOnline\bancada\n8-passthrough\analisa_n8.py 15:01:00 15:04:00 A1080-arquivo --date 2026-12-16 --logs E:\LocadoraOnline\bancada\baseline-2026-12-16\logs-arquivo --glob 'q4096.log*' --out E:\LocadoraOnline\bancada\n8-passthrough\prova-q4096.json
```

Para a sessão real: trocar data/horários/rótulo, apontar `--logs` para pasta arquivada da rodada; acrescentar `--browser caminho-do-csv` e `--resources caminho-do-csv-cpu`. CSV browser: `time,framesDecoded,freezeCount,jitterBufferDelay,jitterBufferEmittedCount` (delay em segundos, contadores cumulativos; horário ISO local). Conferir relógios do PC e host e anotar qualquer diferença antes de T0. O script não coleta nem abre sessão. Janela principal usa T0..T0+600; eventos anteriores estabelecem modo em T0, por isso arquivar desde conexão e apenas uma sessão na pasta. `passthrough_time_pct_conservative` desconta 1 s por transição observada; cobertura/lacunas ainda precisam conferência. Browser aceita amostras até 2 s antes/depois para cobrir os 600 s: zeros nessa janela maior são conservadores; freeze fora do intervalo principal exige conferência manual.

Prova executada contra Q4096 de 16/12: 2 arquivos, 7 perf_summary, 6 video_metrics, sem JSON malformado; FPS enviado médio 29,667, recebido no agente 29,933, perda máxima 0%. Não há CSV browser nessa prova: freezes e latência permanecem null. Arquivo `prova-q4096.json`; isso prova execução do analisador, **não aceite de N8**.

Validação local: 314 testes passaram (suítes card372, card379, card358, repasse, h264_main, PS5 native media/integration, 1080p, fps60 e análise N8). Reproduzido o bloqueio no `stream_options` extraído por AST do commit base e979621: pedido 1080p retorna very_high quando o cenário exige high. Nenhum teste acessou hardware ou sessão real. Avisos existentes: pytest-asyncio e testes de API; não foram desativados testes nem alterado gate.yml.

Revisão R1–R4: 302 testes passaram nas suítes card372/card379/card364/card358/repasse/F1.4 mobile. Cobertura dedicada: N8 ligado com target não-dict (422 preservado), mobile_capacity nos modos encode/passthrough (teto 6000, sem extensão N8 no encoder), e quedas por SPS, REMB persistente, dano e prazo IDR com logging N8 ligado. São guardas defensivas: a validação pública já rejeitava target malformado e a negociação mobile já desligava quality_on; não foi simulada uma regressão inexistente nesses fluxos públicos.

## Dependências do owner/coordenador

Revisar/publicar o PR e confirmar aplicação sem sessões; confirmar jogo/cena já disponível, Chrome/rota e janela de duas horas; realizar as 12 rodadas e câmera; decidir coleta diagnóstica simétrica se taxa de origem/encode_wall faltarem; julgar necessidade de PR para P2/P5 somente se evidenciado; fazer rollback e confirmar estado A0. Executor não mescla, não publica nem reinicia nada.
