# CSP nonce: teste estrito e decisão de build do PR #403

## Conclusão e decisão do owner

No Next 16.5.1, **Turbopack não gera violações CSP no cenário investigado**, tanto em
Report-Only quanto em enforcing. `strict-dynamic` confia no script externo inserido pelo
carregador já autorizado. A falha é do contrato mais estrito do teste, que exige nonce em
todas as tags executáveis do DOM, inclusive nas criadas pelo loader; não é um bug funcional
de segurança demonstrado em produção. A revisão independente confirmou esse resultado.

Por decisão do owner, **Turbopack permanece no build padrão e de produção**:
`npm run build` executa `next build`; `npm start` continua `next start`. CI de build/lint,
`vercel.json`, Build Command e `next.config.ts` não são alterados.
Somente `npm run build:csp:browser` seleciona `next build --webpack`, dedicado ao teste
manual de navegador. Webpack nesse teste serve apenas para preservar seu rigor existente.
O resultado desse bundle de teste não certifica o bundle Turbopack usado em produção.

## Causa da falha estrita

A reprodução inicial em `b70ee12` também se aplica após a migração para `proxy.ts`
do PR #402, incorporada pela base `9bc79d0`. Ao abrir `/checkout/csp-fixture` anonimamente,
a guarda navega para `/entrar`; o loader Turbopack insere um chunk externo sem nonce.
O mesmo chunk aparece em outra tag com nonce emitida pelo fluxo React/Flight.
O runtime gerado em `.next/static/chunks/turbopack-*.js` usa `document.createElement("script")`,
configura `crossOrigin`, `src` e `onerror`, e faz `appendChild`, sem atribuir nonce.

O HTML inicial, os scripts inline de hidratação, a CSP candidata e o cache já estavam corretos.
O parser `getScriptNonceFromHeaders` do Next lê a CSP de requisição, não `x-nonce`.
Adicionar esse header não resolveria o contrato do loader. O proxy, a geração do nonce,
a renderização dinâmica e todas as políticas CSP permanecem intactos.

O teste fortalecido mantém as assertivas originais: nonce em todas as tags executáveis,
rotação por documento e ausência de violações. Também verifica HTML antes da hidratação,
`no-store`, ausência de `unsafe-inline` para scripts, navegação Link/RSC sem recarga com
o nonce original, e sonda inline parser-inserted reportada ou bloqueada conforme o modo.
O diagnóstico da falha inclui a lista sanitizada de violações, sem valores de nonce.

## Execução local e isolamento

Executar em `frontend`, sem backend real, com `API_URL=http://127.0.0.1:9` e
`NEXT_TELEMETRY_DISABLED=1`. Usar o mesmo `CSP_REPORT_ONLY_NONCE` no build e no teste.

| Flag | Build dedicado | Navegador |
| --- | --- | --- |
| `0` | `npm run build:csp:browser` | `npm run test:csp:browser` |
| `1` | `npm run build:csp:browser` | `npm run test:csp:browser` |
| `1` | mesmo build dedicado | `node tests/csp-browser.cjs --enforce` |

Os builds compartilham `.next` e devem rodar **serialmente**. O teste inicia e encerra seu
próprio servidor em `127.0.0.1:3026`, mocka APIs e bloqueia terceiros. Não usar `npm start`
para servir o artefato dedicado como produção. Ao terminar, restaurar flag `0`, enforcement
`0` e executar `npm run build`: isso repõe o artefato padrão Turbopack. Não há variável
de configuração, seleção de bundler ou diretório alternativo no caminho de produção.

Controle negativo: flag `1`, `npm run build` (Turbopack), seguido de
`node tests/csp-browser.cjs` e depois `node tests/csp-browser.cjs --enforce`.
Ambos devem falhar na assertiva estrita do nonce durante a guarda de checkout, mostrando
`CSP violations: []`. Isso preserva a falha relevante sem afrouxar o teste.

## Evidências da revisão solicitada

Validação local desta revisão:

- `npm run build`, flag `1`: passou com Next 16.5.1/Turbopack.
- Teste estrito contra esse build, Report-Only e `--enforce`: ambos falharam como esperado
  em `/checkout/csp-fixture`, com chunk sem nonce e `CSP violations: []` nos dois modos.
- `npm run build:csp:browser`, flags `1` e `0`: passou com Next 16.5.1/Webpack.
- Navegador dedicado off/report/enforce: passou nas 10 rotas; quando ligado, também passou
  na navegação Link/RSC. Única violação: sonda inline intencional reportada/executada ou
  bloqueada, conforme o modo.
- `npm run lint`: passou.
- `node --test tests/csp.test.cjs tests/clientIp.test.cjs tests/clientIpProxy.test.cjs`:
  9/9 passaram.

Artefatos sanitizados ficam em `test-results/conf06-csp-*.json`. O build padrão Turbopack
com flags desligadas é reposto ao final. CI remoto será acompanhado no PR #403;
nenhum resultado de execução anterior deve ser atribuído ao novo SHA.

O PR permanece sem labels conforme instrução expressa. Nenhuma mudança de código fora
de `frontend/`; o antigo `output/csp-nonce.md` foi movido para este documento.
Sem deploy, ativação em produção, acesso à porta 8000, credenciais ou hardware real.
Fluxos autenticados, Safari e hardware não são cobertos pelas fixtures anônimas.
