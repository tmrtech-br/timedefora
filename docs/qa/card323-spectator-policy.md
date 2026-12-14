# Card #323 — política do espectador PS5

Implementação sensível, somente dev/QA. Não houve deploy, alteração de produção,
reinício de serviços existentes ou teste em console físico.

## Contrato e decisão de privacidade

`console_ref()` adiciona apenas `spectator_requires_screen_guard`, normalizada
para booleano com `is not False`, às configurações já enviadas ao agente.
`AgentDelegatingAdapter._target()` transporta esse campo no destino autenticado.
O endpoint de espectador recebe a política em offer e renew; valor ausente ou
inválido restaura a exigência. O runtime aplica a política aos peers existentes.

Somente False booleano explícito dispensa `screen_guard_enabled`,
`spectator_screen_gate` **e `spectator_overlay_gate`** em
`ExistingVideoSource.allowed()`. A dispensa do overlay foi autorizada pelo
coordenador em resposta à pergunta Orca `msg_8a584ea5ddc1` em 13/12/2026:
o overlay também depende do OCR de `_poll_screen()`, que não roda com guard
desligado. Nesse modo não há proteção contra telas privadas ou notificações.

Continuam obrigatórios PS5, quadros brutos Remote Play, mesma sessão, geração,
link e autorização de mídia. Lease, consentimento do jogador A, limite de peers,
saúde de CPU e demais autoridades permanecem nos caminhos existentes.

PS4 não entra na allowlist pelo PUT administrativo. Elegibilidade consulta
plataforma PS5 tanto da reserva quanto do console da sessão física; isso também
impede emitir e validar grants para PS4 previamente cadastrado. A sala devolve
configured=False para PS4 e informa plataforma no estado do espectador; o
componente também oculta controles com estado PS4 mesmo se vier disponibilidade
antiga. A sessão informa plataforma para ocultar a preferência do jogador PS4.
Transmissão pública cadastrada continua independente do espectador privado.

## Evidências reproduzíveis

- Agente: `.venv/Scripts/python -m pytest agent/tests/test_card323_spectator_policy.py agent/tests/test_spectator_overlay.py agent/tests/test_spectator_lease.py -q`: **51 passaram**.
- Backend, na pasta backend: `../.venv/Scripts/python -m pytest tests/test_mel0133_spectator.py -q`: **7 passaram**. PostgreSQL 18 descartável em 127.0.0.1:55433, banco `locaplay_card323_test`, via TEST_DATABASE_URL. A suíte aplica migrations apenas nesse banco de teste.
- Frontend: `node --test tests/spectator-fallback.test.cjs tests/spectator-session.test.cjs`: **11 passaram**; `npx tsc --noEmit`: passou.
- Antes da correção: novos testes do agente reproduziram 2 falhas; executando os novos testes contra os arquivos originais do HEAD, backend teve 4 falhas e frontend teve 1 falha. Os arquivos corrigidos foram restaurados antes da execução final.
- Sem dependências novas no projeto; instalações locais apenas em `.venv` e node_modules ignorados. Avisos existentes de depreciação FastAPI/Starlette.

## Pendências e módulos adicionais encontrados

QA independente e teste físico do owner em PS5-TDF-0001 pendentes. A dispensa de
OCR não garante vídeo se falhar qualquer autoridade remanescente, saúde de CPU,
lease ou fonte bruta Remote Play; esses caminhos não foram contornados.

Além dos arquivos citados no card, o canal passa por services/consoles.py,
gamebridge/agent_client.py e consoleagent/server.py; a preferência ativa exigiu
services/sessions.py e app/jogar/[sessionId]/page.tsx. A sala de espera já encaminha
o estado a SpectatorVideo e não precisou de alteração no seu TSX.

NOTA fora do escopo: o texto informativo de SpectatorPreference e a descrição
administrativa de Params ainda descrevem proteção de tela como obrigatória;
avaliar atualização do consentimento com o coordenador, sem alterar esse texto
neste card.
