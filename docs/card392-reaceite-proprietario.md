# Card 392 — reaceite dos termos do proprietário

O vínculo e as demais escritas protegidas retornam HTTP 403 com o código estável
`owner_terms_outdated` e a mensagem “Aceite a versão vigente dos termos do
proprietário para continuar”. O portal mostra um aviso persistente com acesso a
`/proprietario/termos`. As ações compartilhadas também oferecem esse acesso quando
os termos mudam depois da abertura da página.

`POST /owner/terms/accept` exige proprietário pessoal autenticado, aceite
explícito, todas as cláusulas, senha e hash do texto vigente. Reutiliza a validação
do enrollment, a trava de publicação, o snapshot do texto e a idempotência por
usuário/documento. Insere somente o novo aceite em `owner_enrollment`, com IP,
versão e hash; a auditoria usa `owner.terms_reaccepted`. Não concede papéis, altera
cadastro, repete notificações de inscrição ou modifica evidências anteriores.
Nenhuma migration foi criada ou alterada.

O serviço do vínculo passa a consultar a vigência lógica de `owner_terms.document`,
como o portal, inclusive quando a versão agendada ainda não tem `is_current`.
As exceções existentes para consultas, pausa e retirada de oferta são preservadas.

Os erros `mfa_setup_required` e `mfa_required` levam às Configurações, que oferecem
ativação ou confirmação e retorno ao portal. O único destino aceito por esse fluxo
é `/proprietario`; URLs, queries e caminhos externos não são usados. Senha, NPSSO
e autorizações do vínculo não são persistidos; ao voltar, o proprietário reabre o
vínculo.

## Auditoria das demais ações

As seguintes escritas usam `enrolled_owner` e recebem o mesmo código/mensagem:

- Contas PSN: criação, associação ao console, login, teste, exclusão e etapas de
  start/identify/confirm/revoke do vínculo; atualização de jogos instalados.
- Consoles: criação, edição, exclusão, conexão, qualidade/transmissão,
  testes de rede e execução/cancelamento de diagnóstico.
- Jogos e oferta: criação/edição/exclusão de jogos, janelas de disponibilidade,
  preços, horários, envio/retirada de revisão e publicação.
- Recebimento: confirmação e gravação do destino de pagamento.

`pause_availability` tem verificação própria; a retomada da oferta agora usa o mesmo
código. As exceções existentes para pausar/retirar durante a vigência agendada não
mudaram. `useAction` mantém o erro de termos visível com botão de reaceite, cobrindo
os formulários dessas áreas. Erros de permissão sem relação com termos continuam
com seus códigos originais. O fluxo admin do vínculo preserva a autorização de
equipe e seu retorno MFA existente.

## Validação

Reprodução anterior à correção: o novo teste HTTP recebeu `forbidden` em vez de
`owner_terms_outdated`; o teste frontend recebeu a mensagem genérica.

Banco descartável exclusivo deste worktree: PostgreSQL 16 em
`127.0.0.1:55493/card392_test`, com as migrations existentes da fixture de testes.
Não foram acessados produção, Sony, console físico ou agente real.

- `pytest -q --tb=short backend/tests/test_card392_owner_terms.py backend/tests/test_owner.py backend/tests/test_psapp_flow.py`:
  **47 passaram**.
- `pytest -q --tb=short backend/tests/test_card392_owner_terms.py backend/tests/test_aluguel_console.py backend/tests/test_seg_owner_mfa.py backend/tests/test_card391_owner_mfa.py`:
  **30 passaram**, incluindo preservação do aceite antigo, cadastro/papéis
  inalterados, hash incorreto, repetição idempotente e vigência lógica 2.1.
- `npm run test:features`: **16 passaram**, agora incluindo ownerMfa e ownerTerms
  no comando usado pelo CI. `npm run lint` e `npm run build`: **passaram**.
- Chromium local, API simulada, `owner-terms-v21.spec.ts`: **4 passaram**
  (recusa, aceite, hash alterado e celular/foco); **2 falharam** porque esperam o
  aviso antecipado “Alteração dos termos do proprietário”, que já não existe no
  HEAD de origem. Esses testes foram preservados. O caso mobile passou também
  com movimento reduzido; capturas ficaram em `frontend/test-results/` (ignorado).
- `npm test` completo: **318 passaram / 19 falharam**. As falhas são nos testes
  de ConsoleVideo/ICE, cujo mock não fornece `videoOverlayText`; arquivos de vídeo
  e seus testes não foram alterados pelo card.
- Suíte unitária completa do CI em Windows/Python 3.11: **5.566 passaram,
  34 falharam, 1 erro, 11 ignorados, 81 subtests passaram**. Sete falhas eram
  dublês de conexão que não implementavam a consulta compartilhada; foram
  atualizados mantendo as verificações anteriores e acrescentando validação do
  usuário/documento. Os **131 testes** de segurança, descoberta e vigência passaram.
  As demais falhas ficam em SSRF/ipaddress, controles, WebRTC, cloud/OCR,
  watchdog e diagnóstico de mídia, sem alterações nesses componentes.
- Backend completo após os ajustes de dublês: **1.804 passaram / 2 falharam /
  1 ignorado** em Python 3.11. As duas falhas são diferenças de classificação de
  IP entre Python 3.11 e 3.12. Repetido no **Python 3.12.16**, versão usada pelo CI:
  **1.806 passaram, 1 ignorado, 21 subtests passaram**. Nenhuma regra SSRF foi alterada.
  O teste ignorado não localizou as ferramentas PostgreSQL no PATH; repetido com
  `PG_BIN` explícito em outro cluster descartável, o arquivo
  `test_sec297_audit_privileges.py` teve **2 testes aprovados**, cobrindo também
  privilégios, triggers e rollback.

Logs locais, XMLs e capturas ficam em `output/card392/` e
`frontend/test-results/`, ignorados pelo Git. A suíte unitária completa e o CI são
registrados na descrição do PR. Área sensível: revisão independente e aprovação
humana continuam pendentes; nenhuma etiqueta ou aprovação é aplicada pelo executor.
