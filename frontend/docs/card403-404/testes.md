# Validação dos cards 403 e 404

Os comandos abaixo foram executados no worktree, com respostas de API simuladas nos testes de interface. Nenhum teste usou banco de produção.

- `npm test`: 395 testes passaram.
- `npm run lint`: TypeScript passou.
- `npx playwright test e2e/card404-grid-layout.spec.ts --project=chromium`: 3 passaram; o mesmo teste em WebKit também teve 3 aprovados.
- `npx playwright test e2e/card335-acoes-direto.spec.ts --project=chromium --grep '\((360x800|390x844)\)' --repeat-each=3 --timeout=45000`: 12 passaram após a correção de Escape; em WebKit, os 2 cenários de 390 px passaram.
- Os testes simulados de repasse e de lista de sessões passaram; os 8 cenários de análise de incidentes e aprovação com IA também passaram.
- A bateria `npx playwright test e2e/mel0050-lan-psn-account.spec.ts e2e/mel0055-pin.spec.ts e2e/mel0130-console-edit.spec.ts --project=chromium --timeout=20000` teve 10 falhas e 10 aprovações. Após adaptar o acesso ao menu do proprietário, os cenários de `mel0130` passaram na repetição; permanecem 4 falhas de edição de consoles de proprietário em `mel0050` e 2 expectativas de PIN em `mel0055` (campo segmentado e alvo medido em 42 px).
- A bateria de nove arquivos de proprietário, executada com `--timeout=20000`, teve 33 aprovações e 15 falhas: 11 em `mel0068-registration`, uma em `console-profile-form`, uma em `minimum-duration` e duas em `owner-validation`. A análise de aprovação em `owner-validation` passou após corrigir o fixture e repetir; as demais falhas precisam de avaliação separada.
- A repetição de selo e revisão de aprovações apresentou três falhas ligadas ao selo ou à navegação, e uma falha de texto esperado em `owner-validation`. A execução também encontrou três falhas intermitentes de Escape nos menus; elas foram corrigidas e os 12 cenários móveis repetidos passaram.

As falhas não foram desativadas nem tiveram suas verificações removidas. As quatro falhas de `mel0050` encontram campos de console de proprietário em modo somente leitura, regra presente em `Consoles.tsx` antes destas alterações; as demais divergências precisam de investigação própria.

## Correções após revisão independente

- A `main` foi incorporada preservando o modal de detalhes da reserva; as opções de pagamento e sala continuam sendo links.
- O teste da grade inclui e-mail longo dentro de `<small>`: três cenários passaram em Chromium e três em WebKit, com 1400, 390 e 360 px.
- `npm test`: 397 passaram. `npm run lint`: passou.
- Com `API_URL=http://127.0.0.1:1` no servidor local, passaram 39 cenários direcionados de menus, agentes, detalhes e recuperação, grade, análise de incidentes e suspensão cloud. Outra bateria teve 13 aprovações em foco, Tab, posicionamento, rolagem, moderação, preços, suspensão e cenários simulados de sessões e repasses; a navegação pelo link da sala passou separadamente.
- `e2e/jornada.spec.ts` foi atualizado e listado com `npx playwright test e2e/jornada.spec.ts --list`; sua execução integral não foi feita por exigir backend descartável.
- A tentativa de iniciar o build de produção local com `API_URL=http://127.0.0.1:1; npm run start -- --hostname 127.0.0.1 --port 31991` foi rejeitada pela revisão automática com `blocked by policy`. O coordenador dispensou a repetição local do CT-03 nesse modo; o CT-03 passou no servidor de desenvolvimento isolado e o CI do PR deverá validar o restante.
- O build final com `API_URL=http://127.0.0.1:1; npm run build` passou. Os testes anteriores com falhas, descritos acima, não foram desativados.

Após a nova atualização da `main`, `npm test` passou com 397 testes, `npm run lint` passou e a bateria isolada de navegador passou com 76 cenários em Chromium, incluindo os cards 403, 404, 405–407 e 409–413. Na rodada anterior ao último merge, a grade com e-mail longo em `<small>` passou nos três tamanhos em WebKit. O build integrado foi repetido com `API_URL=http://127.0.0.1:1` e passou.
