# MEL-0012 — handoff da implementação P9

Sessão Orca: `6107aec9-d8c5-4a69-a100-e43efdc6ad8f`; tarefa `task_89437157bf0e`; branch `orca/mel0012-impl`. Worktree exclusivo `E:\LocadoraOnline\_worktrees\mel0012-impl`. Base lida primeiro: relatório `mel0012-analise/output/mel0012_analise.md`. Área sensível de isolamento/streaming. Este relatório acompanha o mesmo commit da implementação; o hash é informado no retorno do worker e no histórico Git.

## Parte A

- `agent/consoleagent/runtime.py:_poll_screen`: depois de revogar prova/incrementar geração, bloqueia e limpa a saída antes de soltar controles. Somente preparo concluído com prova nova reabre a saída. `media_allowed`, guards de track/transporte e fences existentes não foram removidos.
- `agent/consoleagent/links.py:FrameReceiver.set_video_output_blocked`: limpa `latest_video`, evidência de saída e fila H264 via `discontinuity`, tanto no corte quanto na reabertura. Produtor bloqueado não repopula saída/fila; reabertura exige quadro novo e o repasse exige IDR novo. Lock reentrante serializa decode síncrono/publicação e corte/reabertura; não deixa decode já em andamento publicar depois da reabertura.
- `DirectLink`/`PsnLink` preservam o bloqueio na criação de novo receiver. `ChiakiLink.video_frame` deixa de capturar para o jogador durante bloqueio. Não fecha aplicativo, console ou sessão de captura diagnóstica.
- Contrato adicional para revisão do coordenador: `DirectLink.frame` passa a usar `receiver.diagnostic_video`, separado de `latest_video`. OCR e reconfirmação continuam recebendo captura privada; a imagem diagnóstica não é uma fonte WebRTC. `discard_media` usado na abertura recusada também limpa diagnóstico e fila H264.
- `frontend/src/components/ConsoleVideo.tsx`: vídeo fica invisível no render de pausa ou de sessão/token/geração/tentativa diferente da que produziu primeiro quadro. Cobertura opaca em `frontend/src/app/globals.css:.cv-overlay`; cleanup/falha para tracks e remove `srcObject`. Só primeiro quadro da nova tentativa libera visibilidade. Callbacks fechados continuam impedidos de confirmar conexão nova.

Não foi introduzida flag que permita reter imagem após revogação. F3 continua opt-in conforme configuração existente; seu valor real não foi inspecionado nem alterado. Rollback recomendado: coordenador reverte este commit após análise de risco, sem desligar proteção de perfil como solução. Não há migração nem alteração financeira para reverter.

## Evidência sintética

Ambiente isolado `.venv` neste worktree; dependências de mídia com `aiortc==1.17.0`, conforme contrato do projeto; frontend instalado com `npm ci --ignore-scripts --no-audit --no-fund`. Nenhuma instalação em produção.

Vermelho na base original, preservando os testes novos:

- `python -m pytest agent/tests/test_screen_guard.py -k "profile_cut_discards or receiver_profile_block" -q`: 2 falhas esperadas; faltava chamada de descarte no corte e faltava bloqueio persistente no receiver.
- `node --test --test-name-pattern=P9 frontend/tests/playerVideoReady.test.cjs`: falha esperada; elemento não tinha visibilidade protegida.

Verde na implementação:

- `.venv/Scripts/python -m pytest agent/tests/test_screen_guard.py agent/tests/test_video_frame_driven.py agent/tests/test_h264_repasse.py agent/tests/test_audio_latency.py -q`: 188 passaram. Depois de acrescentar os dois casos finais de Chiaki/preparo recusado, `.venv/Scripts/python -m pytest agent/tests/test_screen_guard.py -q`: 52 passaram. São 190 casos distintos aprovados nessas quatro suítes.
- `.venv/Scripts/python -m pytest agent/tests/test_direct.py -k "not test_video_do_modo_direto_chega_ao_cliente_webrtc" -q`: 6 passaram. A exclusão nesta execução de diagnóstico não altera o arquivo nem o teste; a execução completa e a falha são registradas abaixo.
- `node --test tests/playerVideoReady.test.cjs tests/nativeVideo.test.cjs` em `frontend`: 9 passaram.
- `npx tsc --noEmit` em `frontend`: passou.
- `git diff --check`: passou.

Cobertura adicionada: ordem de revogação/descarte versus pad; fila H264 realmente preenchida antes do corte; captura diagnóstica preservada; saída não repopulada enquanto bloqueada; corrida real entre produtor e corte com eventos determinísticos; receiver já criado bloqueado; P-frame recusado antes de IDR posterior à prova; preparo confirmado reabre e invalida geração antiga; preparo recusado não reabre; Chiaki bloqueado não captura para o jogador; render de pausa/troca de token/geração oculta vídeo e exige cobertura opaca. A suíte existente cobre recv pendente, NACK e input antigo.

## Falha preexistente e limites

A execução ampliada incluindo todo `test_direct.py` encontrou timeout em `test_video_do_modo_direto_chega_ao_cliente_webrtc`. O teste foi executado isoladamente com `links.py` e `runtime.py` originais de `HEAD`, restaurados temporariamente, e falhou igualmente (`TimeoutError`, 27,13 s; aviso de fonte sem quadro novo). Não há evidência suficiente para atribuir causa ao host/ICE/dependências; não classificado como flaky. O teste não foi modificado. É pendência de QA/ambiente do coordenador, não resultado verde. Os arquivos implementados foram restaurados após essa comparação.

Não foi executado CI, carga, serviço de desenvolvimento, console físico ou produção. Testes DOM/JSX usam mocks; não demonstram pixels reais em browser/fullscreen/mobile. Validação visual com stream sintético no navegador e CT-05 físico permanecem pendentes de QA/autorização pertinente. A UI ainda depende da atualização de estado existente (poll de 5 s mais rede/backend); a correção garante ocultação ao renderizar o bloqueio, sem prometer apagar pixels no browser no mesmo instante do corte local. Nenhuma mudança na heurística de detecção/OCR ou ativação de F3 foi feita.

## Parte B e próximos responsáveis

Proposta financeira exclusivamente em `output/mel0012_estorno_proporcional.md`: ledger por intervalos e união perfil/vídeo, integração com saldo MEL-0046 e recuperação existente, cálculo inteiro acumulado, idempotência/locks/outbox, auditoria, aprovação humana e riscos. Nenhum código de pagamento foi alterado. Owner deve definir coexistência/substituição de crédito de tempo, arredondamento e autorização financeira antes de implementação.

Coordenador: revisão independente, QA da pendência WebRTC e visual, PR com etiqueta `sensivel`, aprovação humana `thiago-aprovado` com link do PR e CI. Worker não abre PR nem aprova o próprio trabalho. Push somente na branch autorizada; sem deploy, reinício, migração ou acesso ao Trello.
