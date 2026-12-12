# Card #292 — medição offline de referências

Base: `81bca29403cbfc05d57d65685b63c05c340e9773` (origin/main conferida novamente em 12/12/2026).
Sessão: `c4a80ee0-8ac5-4e09-ab83-f31b4571fe1c`. Branch: `orca/bug292-ref-cycle`.
Ambiente exclusivo da worktree: Python 3.11, aiortc 1.17.0, PyAV 18.1.1, Windows.

## Método e resultado

`test_sender_reference_lifetime.py::measure` cria cinco RTCRtpSenders reais,
cada um com uma faixa sintética YUV 16×16 e transporte substituído por um objeto
offline (sem sockets, GPU ou console). Usa o encoder H264/libx264 real, o loop
RTP real e `sender.stop()` real. Confirma criação do CodecContext e slot do
encoder vazio ao fechar. Não é uma negociação de cinco RTCPeerConnections nem
uma medição do processo ConsoleAgent em execução.

Cada configuração executa em processo novo. O GC automático fica desabilitado;
o primeiro resultado é obtido **antes** de `gc.collect()`. O executor padrão é
encerrado antes da amostragem, para não confundir referências transitórias do
WorkItem da thread com ciclos persistentes. Depois se mede também com GC.
Senders e encoders usam weakref; CodecContext não aceita weakref neste PyAV,
então são contados seus IDs entre objetos do tipo VideoCodecContext registrados
no GC. `gc.get_referrers` registra somente os tipos dos donos, sem guardar os
objetos. As métricas também permanecem acessíveis na primeira amostra para
verificar que consultar RTT após liberação é seguro; são soltas antes do GC.

| Configuração, 5 aberturas/fechamentos | Base sem GC: sender / encoder / contexto | Base com GC | Correção sem GC | Correção com GC |
| --- | --- | --- | --- | --- |
| aiortc sem wrappers | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| observe_sender + observe_network | 5 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| telemetria + adaptador FPS | 5 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| telemetria + feedback de repasse | 5 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| telemetria + diagnóstico de transporte | 5 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |

Na base, os donos imediatos dos senders foram células de closures e métodos
ligados: telemetria/FPS = 10 células + 10 métodos; repasse = 15 + 15;
diagnóstico = 15 + 10. A base foi carregada separadamente via `git show` e
`importlib`, sem restaurar ou sobrescrever arquivos de produto da worktree.
O teste inicialmente falhou na asserção de sender zero (5 encontrados).

## Fato versus hipótese

- **Fato:** aiortc 1.17.0 `_run_rtp`, `rtcrtpsender.py:594`, limpa
  `self.__encoder`; os cinco encoders e contextos foram liberados também na base.
- **Fato:** `observe_sender` e `observe_network` fechavam sobre sender e métodos
  ligados dele, formando ciclos. RTT mantido fora do sender também podia
  prolongar sua vida. O repasse capturava sender e `_send_keyframe` ligado.
- **Fato:** `attach_fps_adapter` não captura sender diretamente em `handle`;
  guarda o handler anterior. O encadeamento precisa preservar a correção dos
  wrappers anteriores. A alteração ali é restrita à captura do callback.
- **Hipótese não confirmada:** que esses ciclos mantenham threads libx264,
  sessões NVENC ou VRAM depois de um fechamento concluído. Esta reprodução
  não encontrou retenção de encoder/CodecContext na base.

## Correção localizada

`media_telemetry.py::weak_callback` usa WeakMethod para métodos ligados e mantém
funções comuns compatíveis. `weak_owner` usa proxy fraco para objetos aiortc e
preserva duck types que não suportam weakref. Os wrappers mantêm o objeto vivo
durante a execução do método original, sem possuí-lo depois. RTT retorna None
se o sender já foi liberado; diagnóstico de RTP guarda SSRC numérico.
`webrtc.py::connect_passthrough_feedback` usa esses helpers inclusive no
callback de keyframe da faixa e no wrapper instalado no transporte.
Nenhuma alteração em `_close_peer`, `_closing`, timers, loop ou orçamento.

## Validação e pendências

Com `PYTHONPATH=agent`, executar:

```powershell
.venv/Scripts/python.exe -m pytest agent/tests/test_sender_reference_lifetime.py -q -s
.venv/Scripts/python.exe -m pytest agent/tests/test_sender_reference_lifetime.py agent/tests/test_media_performance.py agent/tests/test_fps_adapter.py agent/tests/test_send_diagnostics.py -k 'not two_loopback' -q
```

Regressão própria: cinco configurações aprovadas; seleção dos callbacks: 33
aprovados, dois testes de loopback não selecionados nesse comando. A execução
ampla desses quatro arquivos mais `test_video_diagnostics.py` registrou 60
aprovados e dois timeouts de áudio em `test_two_loopback_offers...` (30/60 FPS).
Esses dois timeouts foram reproduzidos com os arquivos originais da base.
Em outra execução ampla ocorreu falha intermitente em
`test_pipeline_identical_and_flag_independent`, comparação dos bytes dos planos
redimensionados; também reproduzida na base, sem mudar teste nem implementação.
As falhas locais preexistentes permanecem abertas para QA; nenhum CI foi rodado.

NOTA de descoberta: a prova usa `VideoDiagnostics` e o encadeamento de callbacks
de transporte/repasse já existentes; não modifica outros módulos. O teste novo
e este relatório são os únicos arquivos novos. Dependências foram instaladas
somente na `.venv` ignorada da worktree.

Área sensível: revisão independente e aprovação humana continuam necessárias.
Rebase após merges de #291/#293 é responsabilidade da integração; origin/main
ainda era a mesma base no último fetch. Não houve push, PR, deploy, migração,
reinício, regressivo centralizado, acesso ao Trello ou produção.
NVENC, VRAM e console físico dependem de autorização e validação do owner;
nenhum resultado de hardware é inferido desta prova.
