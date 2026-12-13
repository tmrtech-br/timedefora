# BUG CSP nonce — causa raiz e validação local

Data: 12/12/2026. Reprodução inicial: `b70ee12ab0b6980bded5b3e8288a4e56b7629532`.
Base final: `9bc79d00b5a6db657746e7b79edfa11b0db7665c`, merge do PR #402.
Worktree exclusivo: `E:\LocadoraOnline\_worktrees\csp-nonce-fix`, branch `orca/csp-nonce-fix`.
Sessão Orca: `5ddd5da4-ecd3-41a8-bdea-5c42f753fca0`; tarefa `task_205da63c570e`.

## Causa raiz

O lockfile instala **Next 16.5.1**. `next build` seleciona Turbopack por padrão.
A falha não é a extração/aceitação do nonce inicial pelo Chromium nem ausência de renderização dinâmica.
O middleware original já gera um nonce novo, encaminha a candidata em **CSP de requisição** e publica
a mesma política como **CSP Report-Only de resposta**. `RootLayout` aguarda `connection()` no opt-in.

A reprodução determinística falha ao abrir `/checkout/csp-fixture` anonimamente e redirecionar
por navegação cliente para `/entrar`. Todos os scripts iniciais têm nonce, mas o carregador de chunks
do Turbopack cria um script externo adicional sem nonce. O mesmo chunk aparece também em outra
tag com nonce, emitida pelo fluxo React/Flight. Foram observados 17 scripts executáveis: 16 com
nonce e um externo sem nonce. O teste original aborta em `csp-browser.cjs:79`.

Evidência no runtime **gerado pelo build original**, `frontend/.next/static/chunks/turbopack-*.js`:
o caminho de carregamento cria `document.createElement("script")`, configura `crossOrigin`, `src`
e `onerror`, depois faz `document.head.appendChild(...)`; não atribui `nonce`.
Isso é código do carregador instalado, não uma tag executável criada pela aplicação.

O parser local em `node_modules/next/dist/server/app-render/get-script-nonce-from-header.js`,
`getScriptNonceFromHeaders`/`getScriptNonceFromHeader`, lê primeiro a CSP de requisição,
depois Report-Only, e aceita a sintaxe base64 utilizada. Ele **não consulta `x-nonce`**.
Esse header não era definido pelo projeto, não é necessário para scripts automáticos do Next
e continua ausente na resposta. Acrescentá-lo não corrigiria o carregador do Turbopack.

Distinção importante: a assertiva exige nonce em **todas** as tags executáveis. `strict-dynamic`
pode autorizar um script inserido por outro script confiável mesmo sem nonce. Assim, essa falha
não comprova, por si só, um bloqueio CSP do chunk pelo navegador. O contrato existente do teste
foi preservado, inclusive sua exigência mais estrita sobre as tags após a hidratação.

## Correção

`frontend/package.json`, script `build`: selecionar explicitamente `next build --webpack`.
O caminho de build suportado pelo Next 16.5.1 passa o contrato existente nos modos Report-Only
e enforcing local, incluindo as guardas anônimas que disparavam a falha com Turbopack.
Nenhuma dependência foi atualizada; nenhum runtime em `node_modules` foi modificado.

Não houve alteração própria em `proxy.ts`, `csp.mjs`, layout, configuração de headers ou flags.
A candidata mantém `script-src 'self' 'nonce-…' 'strict-dynamic'` e proíbe handlers/eval;
não foi acrescentado `unsafe-inline` para scripts. A política enforcing legada permanece
integralmente igual no modo Report-Only. A flag continua desligada por padrão.

O teste existente ganhou diagnósticos sem valores de nonce e verificações adicionais:

- nonce já presente em todos os scripts executáveis do HTML recebido, antes da hidratação;
- documento com nonce usa `Cache-Control` contendo `no-store`;
- candidata não permite `unsafe-inline` em `script-src`;
- nonce não é publicado em um header `x-nonce` de resposta;
- Link `/entrar` → `/termos` usa RSC, sem recarregar o documento, mantém o nonce original
  em todas as tags executáveis e não gera violações;
- todas as assertivas anteriores, incluindo rotação por documento, cache padrão e sonda
  inline parser-inserted, permanecem ativas.

Impacto: o bundler de build passa a ser Webpack também com a flag desligada; o comando `dev`
não foi alterado. Não se declara equivalência de desempenho/bundles entre os dois bundlers.
Restaurar Turbopack exige uma versão cujo carregador satisfaça esse contrato e repetir esta matriz.

## Reprodução e resultados

Dependências: `npm ci --offline --ignore-scripts --no-audit --no-fund` (cache local, sucesso).
Executar da pasta `frontend`, com `API_URL=http://127.0.0.1:9` e `NEXT_TELEMETRY_DISABLED=1`.
A mesma flag deve ser usada no build e no runtime.

| Código/build | Comando | Resultado |
| --- | --- | --- |
| Original, nonce=1 | `npm run build` (Turbopack), `node tests/csp-browser.cjs` | Falha reproduzida na guarda de checkout: script externo sem nonce |
| Corrigido, nonce=1 | `npm run build` (Webpack), `node tests/csp-browser.cjs` | Passou: 10 rotas, navegação Link/RSC, zero violações inesperadas; sonda inline reportada e executada |
| Corrigido, nonce=1 | `node tests/csp-browser.cjs --enforce` | Passou: mesmas rotas/navegação; sonda inline bloqueada, disposição `enforce` |
| Corrigido, nonce=0 | `npm run build`, `node tests/csp-browser.cjs` | Passou: páginas públicas estáticas/cacheáveis, scripts sem nonce, sem candidata nem violações |
| Corrigido | `npm run lint` | Passou |
| Corrigido | `node --test tests/csp.test.cjs tests/clientIp.test.cjs tests/clientIpProxy.test.cjs` | 9/9 passaram (antes do #402, o último arquivo chamava-se `clientIpMiddleware.test.cjs`) |

Evidências locais sanitizadas: `frontend/test-results/conf06-csp-report.json`,
`conf06-csp-enforce.json` e `conf06-csp-off.json` (artefatos ignorados pelo git).
O build local final fica com nonce/enforcement desligados. A matriz é repetida após incorporar #402.

O navegador usa apenas `127.0.0.1:3026`, inicia e encerra seu próprio servidor Next,
intercepta todas as APIs e aborta origens de terceiros. Nenhum acesso à API na porta 8000,
credencial, banco, console, hardware real ou serviço de produção. As dependências e os testes
foram executados offline; somente as operações de repositório/PR solicitadas usam Git/GitHub.

## Integração e pendências

No fetch inicial, `origin/main` ainda era `b70ee12`, sem o merge do PR #402 (`middleware.ts` → `proxy.ts`).
O PR #402 foi mesclado durante a investigação. Novo `git fetch origin` e
`git merge --ff-only origin/main` atualizaram este worktree para `9bc79d0`, preservando as alterações
locais, sem force e sem conflito. Assim, a entrega já incorpora #402 e não depende de rebase posterior.
Não houve merge em main nem deploy por este executor.

Área sensível: segurança/CSP. PR sem labels conforme a tarefa; revisão independente e
aprovação humana continuam pendentes. O teste cobre páginas públicas e guardas anônimas,
não fluxos autenticados de pagamento, suporte ou streaming, nem Safari/hardware real.
