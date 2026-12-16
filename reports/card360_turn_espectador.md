# Card #360 — TURN efêmero do espectador

Causa: `spectator_token` devolvia somente ICE estático, o transporte não levava
TURN ao agente e `SpectatorHub.answer` usava apenas o fallback compartilhado.
Assim redes móveis/CGNAT sem caminho direto não tinham relay disponível.

## Implementação

- `backend/app/routers/play.py:spectator_token`: admissão autenticada existente,
  admissão confirmada antes de TURN, preparação/reserva independente antes da chamada externa e revalidação depois dela. HTTP
  Cloudflare fora das transações. Recalcula TTL antes da chamada para descontar
  tempo de preparação. Resposta no-store e fallback STUN quando indisponível.
- `backend/app/turn.py:prepare_spectator_configuration`: reserva própria de 1 GB/h
  por grant sob o mesmo lock/teto mensal global de 800 GB; idempotência, rate limit
  por grant/usuário, TTL até vencimento do grant menos margem de 4 s. Rate limit
  de TURN preserva a admissão STUN. Ticket AES-GCM com discriminador spectator_grant, ID de grant e prazo.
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


## Revisão independente — correções R1/R2

R1 reproduzida por teste antes da correção: erro de preparação ocorria antes do
commit do grant; exceções nas etapas de consulta/construção escapavam do endpoint.
Agora a admissão é confirmada antes do caminho TURN; transação independente e
tratamento genérico de falha preservam STUN sem registrar a exceção externa.
Teste com psycopg.errors.UndefinedTable verifica commit do grant e rollback só
da preparação, sem devolver ticket nem chamar o provedor após falha de reserva.
Negativas reais de autorização continuam recusando acesso.

R2: capacidade `spectator_turn_v1` anunciada no endpoint real do agente e
consultada com autenticação pelo adaptador. Sem anúncio explícito, a emissão
não reserva orçamento nem fornece ticket TURN; a oferta também verifica a
capacidade e remove metadados não suportados. Testes exercitam o construtor
legado RTCSessionDescription(**offer) e agente novo com descrição de backend
antigo, sem ICE efêmero. Não há cache que preserve uma capacidade após downgrade.

Rollout obrigatório: **agente em todos os consoles → migration 107 autorizada →
TURN_ENABLED somente com ok explícito do owner**. Sem restart, deploy, migração
aplicada ou alteração de configuração durante a implementação.

R5 documental: a separação dos tickets decorre do conteúdo spectator_grant vs
sid, não de AAD/domínio criptográfico diferente; a criptografia existente usa
AAD locaplay. Texto ajustado sem mudar o contrato de criptografia.

Validação inicial desta revisão: **53 testes focados passaram**, incluindo
capacidades reais do agente, compatibilidade e falhas TURN isoladas; os quatro
casos iniciais de regressão falharam antes da alteração. Bloco unit completo local repetido: **4988 passed, 24 failed, 47 errors,
41 skipped**, 81 subtests passaram em 232,72 s; evidência em
`output/card360-r1r2-unit.log`. As falhas estão nos grupos previamente registrados
(SSRF/Python 3.11, temporização, cleanup, cloud launch, painel/performance e PS5);
os erros continuam incluindo PostgreSQL descartável ausente e loop encerrado.
Frontend repetido: lint, 7 features, 9 testes do espectador e build aprovados.
Os três shards de integração e autoridade distribuída dependem do PostgreSQL
efêmero do novo CI; CI verde ainda pendente. A revisão independente classificou a falha de performance
anterior como não relacionada; nenhum teste foi relaxado ou desativado.


## Revisão rodada 2 — snapshot histórico e CI

A nova FK da 107 impedia o teste de reconstruir o snapshot 061 ao remover
spectator_grants antes da tabela dependente. Correção restrita ao fixture
rollback-only de `test_migration_preserves_existing_overlaps`: remover
`public.turn_spectator_usage` antes de `public.spectator_grants`, sem CASCADE
adicional, sem alterar a 107 nem as restrições de produção. O teste agora também
confirma que o rollback restaura a tabela turn_spectator_usage.

Busca por DROP TABLE e spectator_grants em backend/tests, backend/unit_tests,
tests e migrations encontrou somente esse ponto de exclusão direta. O teste de
autoridade distribuída recria seu schema inteiro com CASCADE e aplica migrations
selecionadas até 106; não tem DROP TABLE de grants para ajustar. Nenhum outro
fixture precisou ser alterado.

Validação local de sintaxe e diff; sem PostgreSQL/psql/initdb/pg_ctl ou Docker
disponíveis no host para executar integração real. Os blocos de integração serão
executados pelo CI do novo head; não se declara CI verde antes do resultado.
Nenhuma alteração de produção, migração aplicada, reinício, etiqueta ou merge.
