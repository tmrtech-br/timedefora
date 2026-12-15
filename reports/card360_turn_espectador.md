# Card #360 — TURN efêmero do espectador

Causa: `spectator_token` devolvia somente ICE estático, o transporte não levava
TURN ao agente e `SpectatorHub.answer` usava apenas o fallback compartilhado.
Assim redes móveis/CGNAT sem caminho direto não tinham relay disponível.

## Implementação

- `backend/app/routers/play.py:spectator_token`: admissão autenticada existente,
  preparação/reserva antes da chamada externa e revalidação depois dela. HTTP
  Cloudflare fora das transações. Recalcula TTL antes da chamada para descontar
  tempo de preparação. Resposta no-store e fallback STUN quando indisponível.
- `backend/app/turn.py:prepare_spectator_configuration`: reserva própria de 1 GB/h
  por grant sob o mesmo lock/teto mensal global de 800 GB; idempotência, rate limit
  por grant/usuário, TTL até vencimento do grant menos margem de 4 s. Rate limit
  de TURN preserva a admissão STUN. Ticket AES-GCM com domínio/ID de grant e prazo.
- `spectator_transport.offer`: autentica grant, resolve ticket no backend e
  encaminha somente type/sdp e ICE autenticado. Ignora ICE injetado pelo cliente.
- `SpectatorHub.answer`: ICE por peer, sem mutação do fallback. Descrição SDP
  recebe explicitamente type/sdp, pois o novo metadado ICE não é argumento válido
  de RTCSessionDescription. Reutiliza privacidade de logs de aioice/aiortc.
- `frontend/src/lib/spectator-session.ts`: ticket apenas na oferta; getStats no
  estado connected relata somente booleano relay do par selecionado.

Contrato adicional necessário: helper `_private_turn_transport` em
`agent/consoleagent/webrtc.py` precisa identificar também a posição do offer do
espectador. Nova migration **107**, somente criada: tabela por grant porque a FK
da 082 exige game_session. Exclusão do grant pode remover seu detalhe contábil,
mas não diminui o total mensal. Não reaplicar a 082 existente em produção.

## Evidências

Base de comparação: `d75542ab0a8b4a9b54452376ae72778bc5488e7a`.

- Regressão frontend executada contra fonte anterior isolada em output: falha
  em encaminhar fake-ticket (valor undefined). Mesmo teste corrigido passa.
  Comando: `node --test --test-name-pattern="card 360" output/spectator-before.test.cjs`.
- Focados Python: **35 passed**, comando (PYTHONPATH=backend;agent):
  `python -m pytest -q backend/unit_tests/test_card360_spectator_turn.py backend/unit_tests/test_card357_spectator_token_ice.py agent/tests/test_card360_spectator_peer_turn.py agent/tests/test_turn_offer.py agent/tests/test_card347_spectator.py --tb=short`.
- Frontend: `node --test frontend/tests/spectator-session.test.cjs` **9 passed**;
  `npm run lint`, `npm run test:features` (**7 passed**) e `npm run build` passaram.
- Bloco unit completo (backend/unit_tests, agent/tests,
  installer/tests/test_media_requirements.py): **4970 passed, 24 failed,
  47 errors, 41 skipped**, 81 subtests passaram. Evidência local:
  `output/card360-unit.log`. Não foi declarado verde.
- 46 erros exigem BUG261_TEST_DATABASE_URL explícito; também há um erro de loop
  encerrado no teste operational_lease. Sem PostgreSQL descartável, WSL ou Docker
  disponíveis localmente; não foi apontado banco existente nem executada migração.
- Comparação em cópia isolada do HEAD anterior: 21 falhas/377 passes em seis arquivos;
  seleção complementar: 6 falhas/1 passe. **23 das 24 falhas locais** também foram
  observadas sem a alteração (SSRF/Python 3.11, temporização de controle/cleanup,
  cloud launch, painel/performance e PS5). A falha
  `test_receiver_adapter_depth_age_overflow_and_restore` não reproduziu nessa
  comparação e permanece sem classificação; não foi rotulada como flaky.
  Evidências: `output/card360-baseline-failures.log` e
  `output/card360-baseline-additional.log`.
- Os três shards de integração e o bloco de autoridade distribuída devem ser
  executados no PostgreSQL efêmero do CI do PR. CI verde ainda pendente.

## Revisão e reteste

Área sensível: revisão independente Claude e aprovação humana exigidas.
Não rotulado nem mesclado conforme despacho. TURN_ENABLED permanece desligado.
Nenhum deploy, restart, migração em produção ou teste físico foi feito.

Após autorização do owner para habilitar TURN e testar em 5G/CGNAT: abrir o
espectador, confirmar ICE connected e log espectador_relay com relay=true,
verificar vídeo, renovação da allocation e vencimento do grant (até 60 s).
Repetir com TURN desligado e verificar fallback STUN. Medir banda real.
O aiortc usa só o primeiro TURN da lista; a ordem do provedor é preservada,
sem failover automático garantido. O teto limita emissões, não corta allocations
existentes na Cloudflare; monitorar consumo do provedor.
