# MEL-0029 fase 1: coleta opt-in, PS4 e PS5

A chave `performance_diagnostics_enabled` nasce `false`. Nenhum config de produção
foi alterado. Quando ligada por configuração local, cada conexão WebRTC cria um
`PerformanceDiagnostics`, derivado de `VideoDiagnostics`, e um escritor. Desligada,
não importa o coletor no hub, não lê psutil/git, não agenda sondas, não cria thread
nem arquivo e não chama `thread_time`. Os caminhos existentes só ganham testes de
presença da opção; não existe alegação de literalmente zero instruções de CPU.

`performance_diagnostics_dir: null` resolve para `diagnostics` ao lado do JSON
real lido por `config.load`, inclusive quando definido por variável de ambiente.
Diretório explícito relativo segue o diretório de trabalho. Configuração criada
em memória usa o diretório do config padrão. Não habilitar para produção nesta fase.

## Contrato dos dados

- CSV schema 1, `ts_monotonic_s`, janela em segundos, UUID aleatório da conexão,
  plataforma estritamente `ps4|ps5`, commit curto ou `desconhecido` e flags booleanas
  permitidas. Renegociação começa uma conexão opaca nova. Nenhum ID do console,
  sessão comercial, nome de usuário, IP, SDP, token ou payload é exportado.
- CPU do processo: delta user+system por janela; percentuais de um núcleo lógico
  e da máquina explicitamente separados. **É CPU compartilhada do processo**:
  não somar a mesma coluna de dois CSVs para atribuir consumo por console.
  Threads: delta de CPU em segundos por native_id, nome quando reconhecido por
  lista segura; nomes arbitrários viram `desconhecido`. Threads novas sem baseline
  entram na próxima janela; threads encerradas entre amostras não são recuperáveis.
- Loop: callback `call_at` a cada 100 ms, desvio em relação ao prazo original,
  stalls estritamente maiores que 50 ms. Histogramas com limites superiores fixos
  0.1/0.5/1/2/5/10/20/50/100/250/500/1000 ms e infinito; percentis são limites de
  baldes (aproximados), máximo é o valor observado. Nenhuma amostra é perdida por
  reservatório. Profundidade do receptor tem histograma exato 0..5000, observado
  em append/popleft e a cada 100 ms; percentil por observações, não ponderado no tempo.
- Executor padrão: qsize defensivo e uma sonda por segundo, no máximo uma pendente.
  Ausência/erro de qsize deixa coluna vazia e incrementa `executor_indisponivel_n`.
  Espera é da sonda no pool compartilhado, não atribuição por tarefa.
- Receptor: adaptador da deque original mantém semântica/maxlen/clear; registra
  idade até consumo, máximo, p95 e estouro antes de limpar. Envoltórios de métodos
  **por instância** medem decrypt e `_fec_decode`; contadores FEC são deltas dos
  contadores existentes. **Nenhum arquivo de pyremoteplay foi alterado.** Hooks
  são restaurados no fechamento e nunca instalados com a opção desligada.
- Codificação: parede e `time.thread_time` do chamador, histogramas por quadro e
  `thread_count` do contexto quando conhecido. CPU da thread chamadora exclui os
  workers nativos do x264: eles entram na tabela de threads/CPU do processo.
  Tempos não alteram encoder, resolução, imagem, bitrate ou protocolo.
- Controles: recebimento local no DataChannel, intervalos, profundidade da fila,
  bufferedAmount quando disponível, tempo até callback e **até `_send_feedback`
  terminar o envio local**. Hooks no controlador/stream preservam a espera do loop
  de transporte. Eixos usam correspondência com snapshot do controlador; histórico
  limitado a 128 estados exclusivamente em memória, nunca serializado. Sequências
  de correlação limitadas a 256. Comandos coalescidos contam quando enviados; não
  se inventa latência para comandos sem mudança ou rejeitados. Uma mensagem que
  gera vários pacotes conta o primeiro envio correlacionado. Não mede aplicação no
  console, rede ponta a ponta nem input-to-photon. Callback sem transporte nativo
  produz apenas `control_callback`, deixando `control_internal` vazio.
- Rede: bytes de AV Remote Play recebidos + bytes enviados pelo stream + counters
  DTLS (áudio/vídeo/controle/overhead). São os fluxos observados da sessão; tráfego
  API/autenticação e controle Remote Play não-AV recebido não são atribuídos.
  Rede total da máquina vem separadamente de psutil/Get-NetAdapterStatistics e
  pode incluir adaptadores virtuais. Bitrates reais de vídeo e áudio vêm das
  métricas existentes e RTP outbound respectivamente; indisponível é vazio.

## Escrita, limites e encerramento

Para gerar `perf_summary` e os CSVs usados por `tools/analisar_bancada.py`, configure por agente `"perf_summary_enabled": true`; o padrão é `false`. Um `config.json` existente com `"perf_summary_enabled": true` explícito continua ligado. Com a coleta habilitada, o callback só entrega um sinal numa fila limitada de 8 entradas por sessão.
Agregação para CSV/log, psutil, git, abertura, flush e retenção rodam no escritor,
fora do loop e da codificação. No intervalo configurado por `perf_summary_interval_s` (padrão 10 s), sai `perf_summary {json}` e uma linha CSV;
fechamento solicita a janela parcial final sem bloquear o loop com join. O
escritor drena a fila e termina. Erros não imprimem caminhos/valores de exceções.

Limites padrão: 12 arquivos `perf-*.csv`, 8 MiB por arquivo, compartilhados entre
escritores do processo. Rotação repete o cabeçalho. Um lock serializa retenção;
arquivos ativos de outras sessões não são removidos. Se todos os slots estiverem
ativos ou a linha não couber, descarta a observação. `descartados_n` é cumulativo
(fila, retenção/linha grande ou correlação cheia); erros de coletor/escritor também
são cumulativos e aparecem na próxima saída viável. Falha de disco não interrompe
jogo. A pasta dedicada não deve conter CSVs `perf-*` de outra aplicação.

## Ferramentas e verificações locais (06/12/2026)

Python utilizado: `E:\LocadoraOnline\_envs\agent-win313\Scripts\python.exe`,
sempre neste worktree, com `PYTHONPATH=agent`. Nenhuma sessão real, console,
produção, migração, restart, dependência, push ou commit.

- `tools/bench_parallel_encode.py --max-n 2 --seconds 0.5 --smoke --output output/mel0029-encode-smoke.json`:
  4 cenários N=1/2, pacing 30 fps e teto de vazão; 4,85 s incluindo preparação.
  Fonte de alto movimento reutiliza `synthetic`/`resize` do benchmark existente.
  Cada worker possui frames/contexto próprios. CPU de thread por quadro e CPU de
  processo/máquina separadas. Contagem de atrasados compara conclusão ao prazo de
  um quadro. Não foram executados N>2 nem testes longos.
- `tools/bench_fec_ctr.py --seconds 0.01`: 14 casos, tamanhos 1024/1400 bytes,
  (k,m)=(8,2)/(32,4)/(64,8), perdas 1/m; gera paridade compatível e verifica a
  reconstrução antes de medir. AES-CTR usa chave/IV sintéticos. MB/s decimal,
  parede e CPU em us/pacote; FEC divide por k pacotes-fonte por decode, não por
  pacote perdido. Sem rede ou console.
- `tools/bancada_pc.ps1`: somente validação AST PowerShell, aprovada; não executado.
  Duração/intervalo/saída/cenário e `AgentProcessId` (PID explicitamente fornecido,
  senão métricas do agente ficam indisponíveis). Lê contadores, traduz nomes pelo
  registro em Windows localizado, tenta sensor térmico/nvidia-smi. Ausência de
  sensor/provider retorna `indisponivel`; não altera máquina nem serviços.

## Smoke de overhead: evidência e limites

Artefato reproduzível entregue em `output/overhead_smoke_wrapped.py`; dados em
`output/mel0029-overhead-wrapped.json`. Quatro rodadas OFF/ON/ON/OFF de 2 s, no mesmo
processo, duas sessões simuladas ps4+ps5. Cada sessão: 1000 pacotes/s de 1400 bytes,
append/popleft/decrypt com os **envoltórios reais**, 33 observações de encode/s e
100 controles/s. Nenhuma criptografia/encode real nessa comparação: isola o custo
da medição. Janelas mantidas em 10 s, sem antecipar coleta; finalização escreve a
janela parcial. Inclui inicialização, psutil, git e saída final. Tempo total 8,25 s (quatro rodadas, incluindo finaliza??o).

CPU total normalizada por 8 processadores lógicos, usando delta `process_time` /
parede / núcleos * 100: OFF médio 0,0973%; ON 0,9675%; diferença **+0,8702 ponto
percentual** neste smoke. Resolução do clock Windows, carga externa e duração curta
impedem tratar isso como garantia do alvo <=+2 pp na partida. A medição oficial A/B
na bancada permanece pendente e deverá incluir codificação real e janelas de 10 s.

Primeiro ensaio artificial (5000 pacotes/s por sessão, forçando snapshots a cada
300 ms) deu +5,98 pp; não representa a cadência contratada de 10 s. Investigação
isolada: seis chamadas psutil.Process.threads custaram 0,266 s de CPU nessa máquina.
Depois, sem antecipar snapshots, um smoke de 1000 pacotes/s deu +1,41 pp. Um ensaio intermedi?rio com hooks reais deu +0,87 pp; o ensaio
final acima repetiu a carga ap?s distinguir cleanup de overflow na fila. Nenhum desses ensaios
substitui a bancada e não se aumentou a cadência de produção.

## Testes

`agent/tests/test_perf_diagnostics.py` cobre configuração estrita, opção desligada,
PS4/PS5, vida da sessão/hub, CSV/log e privacidade (inclusive nomes de threads),
fila limitada, disco/coletor falhando, loop bloqueado, executor indisponível/espera,
receptor/overflow/idade, deltas de CPU/FEC/rede, encoder CPU/parede, envio assíncrono
real do controlador simulado, restauração de hooks e retenção concorrente.
Os testes existentes de mídia/telemetria/config/WebRTC também são executados.

WebRTC de janela falhou neste ambiente por `init.tcl` ausente e saída fallback
1280x720 em vez de 640x360. Reproduzido com os cinco módulos consoleagent originais
extraídos de `8bc090a` em `output/base-8bc090a`, antes da aplicação do patch: mesma
falha. Não se alterou nem se afrouxou o teste. Evidência em
`output/mel0029-webrtc-base.txt` e `output/check_base_webrtc.py`.

Primeira su?te completa: 2602 passaram, 9 skips, 14 falhas (13 conhecidas
na abertura + WebRTC/Tcl reproduzido na base), 174,23 s. A revis?o final adicionou
regress?es que distinguem limpeza normal e overflow real, preservando stop do
AVHandler. Os resultados definitivos ficam nos artefatos de verifica??o em output/.

Verifica??o final: `PYTHONPATH=agent python -m pytest -q agent/tests -p no:cacheprovider --tb=short --disable-warnings`:
2604 passaram, 9 skips, 60 subtests aprovados; as mesmas 14 falhas, em 172,08 s.
Nenhuma falha nova de produto. A rodada focada ap?s a corre??o da contagem de
limpeza/overflow deu 150 aprovados e as mesmas 14 falhas (inclui os 39 casos novos
de desempenho e todos os arquivos exigidos). Testes e regras existentes preservados.
A bancada grava QPC absoluto em `ts_monotonic_s`, compat?vel com o rel?gio monot?nico
do Python no Windows, al?m de tempo decorrido, intervalo solicitado e janela real.
Syntax AST novamente aprovada; a bancada n?o foi executada.

Patch ?nico: `output/MEL-0029-fase1.patch`, 13 arquivos. Verifica??o de aplica??o
contra c?pia da base 8bc090a e verifica??o reversa na ?rvore implementada aprovadas.
Sem commit por instru??o expl?cita (metadados .git fora da escrita permitida).
