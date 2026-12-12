# Card #268 — orçamento global opt-in do ConsoleAgent

Implementação sensível, somente na worktree `bug268-orcamento-recursos`.
Não houve deploy, reinício, banco, Trello, push, PR, regressivo centralizado,
encoder real, sockets de teste ou acesso a console físico nesta execução.

## Decisão aprovada e fronteiras

O coordenador aprovou em `msg_f7d0d94e7581` o controlador opt-in injetado no
WebRtcHub, admissão antes de substituir peers, retenção até fechamento comprovado,
sexta sessão dependente de política aprovada e parâmetros sintéticos até #263.
#269/#270/#271 ainda não têm arquivos reservados; #268 define a API abaixo.
Esta entrega NÃO homologa cinco consoles físicos nem ativa limites em produção.

- #268: `resource_budget.py`, ganchos mínimos no hub e gancho pré-fallback.
- #269: seleção/level NVENC; #289 (level 3.2) permanece intacto.
- #270 e cards #290–#293: isolamento, áudio, threads e limpeza.
  STAB-274-01/02 não foram corrigidos aqui; STAB-274-03/04/05 permanecem próprios.
- #271: consumidor de sinal seletivo e aplicação de qualidade com histerese.
  Esta entrega não muda bitrate, resolução, FPS ou reservas comerciais.

## Fatos observados versus hipóteses

| Evidência | Fato | Limite da conclusão |
| --- | --- | --- |
| `video_encoder.py:147`, `HardwareH264._encode_frame` | Antes do gancho, cada falha de hardware abria libx264 sem árbitro global; regressão reproduzida offline | Não mede custo real de fallback |
| `WebRtcHub.answer` | Nova admissão é atômica; reconexão transfere reserva após cleanup comprovado | Falha real de cleanup impede reutilização segura do slot |
| `webrtc.py:924`, callback de `_close_peer` | Reserva só libera após fechamento bem-sucedido do peer e fim de encode em voo; descarte de transporte sozinho não basta | Falha permanente de fechamento pode reter orçamento indefinidamente, de forma observável |
| `links.py:717/1228`, `webrtc.py:235` | Vídeo decodificado publica o último frame, sem nova fila neste controlador | Fila nativa anterior ao decode não é limitada por este módulo |
| `media_telemetry.py:397`, `observe_sender` | Factory é por sender; versão incompatível recusa o modo com orçamento | Não há troca global de encoder nem monkeypatch global da biblioteca |
| `runtime.py:879`, `_schedule_idle_release` | Timer de reconexão/ociosidade é outro mecanismo | STAB-274-05 fica para card próprio |
| `server.py:86`, `create_app` | Hub continua sem orçamento por padrão | Ativação no servidor depende de futura integração explicitamente calibrada |

O laboratório #273 já reportou `720p60_nvenc_5s_stable` com RX p50 de 46 FPS,
controle p95 de 1080,11 ms e gate FAIL; 1080p60 caiu para software. #264 registra
alta variância com apenas duas repetições. Esses são fatos dos relatórios existentes,
não novas medições. Não autorizam transformar parâmetros sintéticos em capacidade.
#274 registrou rotação sintética sem recursos vivos após GC, ciclos de referência,
falhas de fechamento e bloqueio correto da carga quando o guarda detectou processo
compatível com ConsoleAgent. Nenhum achado desse relatório prova retenção de NVENC
em hardware real ou capacidade física do PS5.

Hipóteses pendentes: custo CPU/MiB por perfil, custo extra de fallback, slots NVENC
seguros, margem de VRAM, cinco sessões na carga homologada e eventual sexta sessão.
Precisam de #263, bancada autorizada e janela exclusiva; #262 tem prioridade A/B e
o soak #265 não pode concorrer com esta carga. Não foi solicitada nem usada janela.

## Contrato público para integração

`ResourceBudget(BudgetPolicy(...))` é uma instância única por processo/host,
compartilhada por todos os hubs participantes. Não coordena processos distintos.
`Resources(cpu, encoder, memory, queues)` declara unidades CPU calibradas,
slots de encoder/GPU, MiB e slots de fila. Deve incluir pior caso de decode,
áudio, frames, threads e VRAM na margem aprovada; não é medição por sessão.

Todos os custos são explícitos: `total`, `per_session`, `software_extra`,
`software_limit`, `max_sessions`, `max_inflight`. Recursos são imutáveis,
finitos e não negativos. Política acima de cinco exige
`extra_sessions_approved=True`; esse valor deve vir de configuração confiável
aprovada, nunca do corpo da oferta ou do cliente. Não existe alteração da
capacidade anunciada/reservas, nem leitura de configuração de produção.

1. O integrador injeta `WebRtcHub(resource_budget=budget, ...)` antes de aceitar
   sessões. Nunca anexar a hub com peers já existentes, que não foram contabilizados.
2. Alimenta `budget.pressure(cpu=..., gpu=..., memory=...)` com frações de uso
   medidas no host. Ausência, valores inválidos ou idade acima de `sample_max_age`
   bloqueiam novas admissões. Fallback de peer ativo trata amostra vencida como
   desconhecida, preservando os limites estáticos. O padrão de idade é 30 s e o limiar é 0,8;
   esses parâmetros são ajustáveis e não homologam limites físicos. Sessões ativas
   não são encerradas por falta de amostra ou pico global.
3. `admit(software=False)` reserva um peer, inclusive negociação/fechamento.
   `software=True` reserva também slot/custo software atomicamente, com rollback
   integral se não couber. O hub usa software antecipado em caminhos incertos;
   só H.264 com hardware configurado, preferido, sem modo experimental e sem
   caminho 1080p dispensa essa reserva inicial conservadora.
4. `Lease.software()` é idempotente, thread-safe e executa ANTES de abrir fallback.
   Mantém a reserva GPU até cleanup, pois falha de encoder não prova liberação.
   `software_extra` acrescenta CPU/memória/filas explicitamente ao custo base.
   Estouro levanta `ResourceDenied` somente no sender afetado; não reconfigura
   os demais. O sender pode encerrar vídeo e exigir reconexão; não há promessa de
   continuidade do encoder defeituoso quando fallback não cabe.
5. `BudgetedEncoder` limita frames em voo sem criar fila; excesso devolve payload
   vazio com timestamp RTP. Exceção de encode devolve o slot em `finally`.
   O aiortc serializa encode por sender. A fila de decode nativa fica fora desse
   limite; sua contenção requer trabalho próprio e medição na janela autorizada.
6. `Lease.release()` é exclusiva de cleanup comprovado, idempotente e adiada
   enquanto houver frame em voo. Timeout não libera. O hub associa cada lease ao
   peer concreto, não ao identificador de sessão reutilizado na reconexão.
7. `budget.quality_signal()` devolve um token opaco por chamada sob pressão alta,
   em rodízio entre leases; nenhuma mudança coletiva. #271 mapeia o token por
   `entry['resource_lease'].token`, usa métricas individuais para selecionar ajuste,
   aplica cooldown/histerese e ignora tokens de peers em fechamento. Este módulo
   não implementa controlador de FPS/bitrate concorrente ao #271.
8. `budget.snapshot()` expõe alocação, limite, pressão, frames em voo, software,
   última decisão e contadores de recusa/descarte. Sem dados de console/jogador.
   O integrador deve publicar essa visão na telemetria operacional apropriada;
   nenhum endpoint novo ou coletor pesado foi introduzido neste card.

## Comparação determinística 1/3/5 e evidência

Política exclusivamente sintética: total CPU=10, encoder=5, memória=1000 MiB,
filas=10; cada peer custa (1,1,100,1), software extra=(2,0,50,0), um software
global e um frame em voo por peer. Não copiar esses números para produção.

| Sessões no modelo | CPU reservada | Slots encoder | MiB declarados | Filas reservadas | Resultado |
| --- | --- | --- | --- | --- | --- |
| 1 | 1 | 1 | 100 | 1 | Admitida e liberada |
| 3 | 3 | 3 | 300 | 3 | Admitidas e liberadas |
| 5 | 5 | 5 | 500 | 5 | Quinta preservada; sexta recusada sem alterar alocação |

Concorrência: 30 tentativas em oito threads admitem exatamente cinco leases;
cinco tentativas concorrentes de fallback admitem exatamente uma. Saturação de
CPU, encoder, RAM ou filas é recusada. Pressão desconhecida, alta ou vencida
recusa novas reservas. Software sem CPU/slot livre não vaza reserva parcial.
Qualidade sugere uma lease por chamada e alterna justamente entre elas.

Regressão vermelha: sem o gancho pré-fallback em `video_encoder.py`,
`test_hardware_failure_reserves_software_before_fallback` falhou com
`DID NOT RAISE ResourceDenied`: os dois encoders executaram fallback. Nenhum
encoder real foi aberto; a falha e o encode são injetados no método base.

Validação final na worktree, Python 3.13 do ambiente existente, sem instalar dependências:

```powershell
$env:PYTHONPATH='agent'
& E:/LocadoraOnline/_envs/agent-win313/Scripts/python.exe -m pytest agent/tests/test_resource_budget.py agent/tests/test_bug0088_peer_close.py -q
# 35 passed (25 novos casos parametrizados + 10 regressões de cleanup)
$env:PYTHONPATH='agent;tests/performance'
& E:/LocadoraOnline/_envs/agent-win313/Scripts/python.exe -m pytest tests/performance/test_streaming_lab.py -q -k 'safety_guards or host_guard or refuse_before_starting or physical_hardware'
# 22 passed, 17 deselected; somente guards e testes negativos offline
```

Os testes também cobrem cancelamento, falha antes de anexar peer, fechamento
falho, descarte DTLS/ICE sem fim do peer e cleanup enquanto encode está em voo.
Não foram executados testes reais de loopback/encode, soak, GPU ou hardware.
CI e revisão independente ficam para o coordenador. O aviso preexistente de
`pytest_asyncio` sobre fixture loop scope não alterou os resultados.

## Rollback e riscos restantes

O padrão `resource_budget=None` conserva comportamento anterior. Para rollback
da futura ativação: suspender novas admissões no integrador, drenar/confirmar
fechamento de todos os peers e leases e retirar a injeção na próxima inicialização
autorizada. Não trocar/remover o budget de uma hub viva: mistura peers contabilizados
e não contabilizados e invalida limites. Reversão do commit também precisa seguir
o fluxo de aprovação/publicação; executor não reinicia serviços.

O modo desativado mantém o fallback legado sem limite; rollback abre mão desta
proteção. Retenção por cleanup falho pode reduzir disponibilidade até recuperação
dos cards próprios; é preferível a reutilizar recursos não comprovadamente livres.
Reconectar na capacidade cheia fecha o peer anterior com segurança e transfere a
reserva sem readmissão nem margem extra; falha de cleanup retém o slot. O modo opt-in não
se apresenta como correção ativada em produção nem como aceite de PS5 físico.

## Revisão R1 — substituição sem capacidade extra
Reconexão mantém a reserva antiga durante cleanup e transfere atomicamente o custo para uma nova lease após peer.close bem-sucedido e zero frames em voo. Não há sobreposição de peers nem janela para outra admissão roubar o slot. O teste de cinco reconexões simultâneas em 5/5 falhou antes com session_limit e passou depois; 36 testes afetados passaram. Esta regra substitui a limitação de reconexão cheia descrita anteriormente; falha real de cleanup ainda impede substituição segura.

## Revisão R2 — watchdog de fechamento
Um watchdog por peer com orçamento (30 s, configurável no construtor) marca cleanup_quarantined e incrementa cleanup_pending no snapshot quando não existe prova de fechamento. Emite alarme resource_budget.cleanup_pending com ação de recuperação; não cancela pc.close nem libera CPU/GPU por timeout. A reserva continua contabilizada, inclusive em falha de controles ou de transporte; confirm_closed pode acompanhar cleanup e a conclusão comprovada remove a quarentena. Não altera retries dos cards STAB-274-02. Teste vermelho/verde cobre peer travado, marcação sem liberação e liberação posterior comprovada; 37 testes afetados passaram.

## Revisão R3 — pressão desconhecida em sessão ativa
Amostra vencida, ausente ou inválida representa pressão desconhecida no fallback de peer já admitido, não sobrecarga comprovada. Lease.software preserva o fallback quando os custos e o limite global permitem e registra active_pressure_unknown; pressão alta recente ainda é recusada. Nova admissão continua bloqueada por amostra ausente/vencida, sem relaxar slots globais, CPU, memória ou filas. Os quatro testes de pressão falharam antes e passaram depois; 40 testes afetados passaram. Esta regra substitui a afirmação anterior de que toda amostra vencida bloqueia fallback ativo.
## Revisão R5 e fechamento da rodada

Quatro casos adicionais exercitam answer → _answer → close → release reais, sem
substituir _answer: software, hardware configurado, cinco peers com reconexão
simultânea em 5/5 e recusa quando observe_sender não pode ser instalado. Os objetos
RTCPeerConnection, SDP, transceivers, sender e cleanup são reais; somente
gather/connect internos são interceptados antes de ICE/DTLS/RTP. Guards de teste
falham se RTCIceGatherer.gather, create_datagram_endpoint ou encoder_for forem
chamados. Isso cobre negociação e orçamento sem validar transmissão ou desempenho.

R4 foi lida: a classificação conservadora de hardware_path permanece sem calibração,
conforme revisão, sem alterar seleção/level NVENC nem duplicar #269. O integrador
ainda precisa de feeder de pressão e telemetria operacional; watchdog apenas
sinaliza quarentena e não autoriza reinício nem reutilização sem prova.

Validação final isolada:

```powershell
& E:/LocadoraOnline/_envs/agent-win313/Scripts/python.exe -I -B -m pytest -p no:cacheprovider -o pythonpath=agent agent/tests/test_resource_budget.py agent/tests/test_bug0088_peer_close.py -q
# 44 passed
& E:/LocadoraOnline/_envs/agent-win313/Scripts/python.exe -I -B -m pytest -p no:cacheprovider -o pythonpath=tests/performance tests/performance/test_streaming_lab.py -q -k 'safety_guards or host_guard or refuse_before_starting or physical_hardware'
# 22 passed, 17 deselected
```

Total: 66 aprovados, sem encoder real, sockets de mídia, carga, instalação ou
produção. R1/R2/R3 têm testes vermelhos anteriores e verdes posteriores; R5
acrescenta cobertura do fluxo real. Revisão independente, CI e homologação física
continuam pendentes. O relatório final usa UTF-8 também nas notas da rodada.
