# CONF-06 — rollout da CSP

## Estado e limites

> **Política em vigor (desde o card 533, etapa B):** veja a seção "Card 533 — Etapa B" no fim do documento.
> O build padrão troca o `'unsafe-inline'` de `script-src` por hashes ou nonce, exceto em `/jogos/[slug]`.
> O texto abaixo descreve a candidata por nonce em todas as páginas (flag, desligada por padrão).

Sem o build de hashes (`next dev`, `next build` direto ou `CSP_HASHES=0`), a CSP enforcing antiga de `next.config.ts` vale sem mudanças.
`CSP_REPORT_ONLY_NONCE` é uma flag do servidor **desligada por padrão**: ausente, vazia, `0`, `true` ou
qualquer valor diferente de `1` preserva páginas sem nonce, sem CSP candidata e sem novo `no-store`.
`RootLayout` não chama `connection()` nesse modo; a otimização estática permanece disponível.
Com o valor exato `1`, o proxy (`proxy.ts`) acrescenta a candidata em `Content-Security-Policy-Report-Only`
e o layout usa renderização dinâmica. Ativar inicialmente apenas em Preview/amostra autorizada.
Report-Only não bloqueia conteúdo adicional e **ainda não elimina o risco de scripts inline da política antiga**.
Não há report-uri, report-to, endpoint de coleta, amostras de script, persistência de relatórios de usuários ou serviço externo novo.
As violações são observadas no navegador. O teste local salva apenas diretiva, origem (sem caminho/query) e disposição.

`CSP_ENFORCE` é uma variável **do servidor**, ausente/desligada por padrão. Apenas o valor exato `1`
com `NODE_ENV=production` **e `CSP_REPORT_ONLY_NONCE=1`** promove a candidata para o header enforcing nas páginas.
Sem a flag de nonce, `CSP_ENFORCE=1` sozinho não altera nada. Com nonce ligado, valores
`true`, `yes`, `0`, vazio e ausência em CSP_ENFORCE mantêm Report-Only. Em desenvolvimento nunca promove
(o HMR pode usar eval e gerar relatórios; a candidata não permite eval em nenhum ambiente).
Não ativar em produção antes de revisão independente e QA abaixo.
A retirada de `CSP_ENFORCE=1` retorna a Report-Only se nonce continuar ligado; não há promoção automática.
**A flag de nonce deve ter o mesmo valor no build e na execução.** Sua mudança exige novo build/deployment:
um build estático não pode ganhar nonces por mera troca da variável em runtime, e um build dinâmico já gerado
não volta a ser estático sem rebuild. As duas leituras da flag ficam no escopo do módulo, antes do render.
Para rollback completo, desligar ambas as flags e refazer build/deployment pelo coordenador autorizado.
A candidata por nonce não muda `next.config.ts` (a etapa B do card 533 mudou). O nonce é para documentos/RSC.

## Fatos confirmados no código

| Recurso | Evidência / consequência |
| --- | --- |
| Next 16.5, React 19 | Versão instalada pelo lockfile; bootstrap e hidratação inline exigem nonce. `proxy.ts` usa 32 bytes aleatórios por request, sobrescreve a CSP de entrada e encaminha a candidata ao renderer. O header de request não impõe enforcement no browser. |
| Renderização | `app/layout.tsx`, `RootLayout`, só aguarda `connection()` quando CSP_REPORT_ONLY_NONCE=1. O nonce não pode vir de HTML pré-renderizado. Apenas no opt-in a resposta privada/no-store evita reaproveitamento em cache compartilhado. |
| Estilos | `AuthCard.tsx`, `AiAssistant.tsx`, `GameCard.tsx`, gráficos e diversas páginas usam `style={}` e variáveis CSS dinâmicas. Nonce em `<style>` não autoriza esses atributos. Mantido `style-src 'self' 'unsafe-inline'`; CSS e fontes Poppins são locais (`app/layout.tsx`). Não há Tailwind, styled-jsx explícito, `next/script`, Vercel Analytics ou Speed Insights no código/dependências pesquisados. |
| Scripts próprios | `app/page.tsx` contém JSON-LD inerte (`application/ld+json`), sem código executável. Não gerou violação no Chromium local. Scripts executáveis gerados pelo Next recebem nonce automaticamente, verificados no HTML servido. |
| API e cookies | `lib/api.ts`, `api()`, usa `/api` com credenciais same-origin; `next.config.ts` faz o rewrite para `API_URL`. A assinatura de IP em `/api` permanece na função existente `signedClientHeaders()`. |
| WebRTC | `ConsoleVideo.tsx`, `call()`, faz fetch de config/offer/ICE em `/api/sessions/...`; `RTCPeerConnection` recebe `ice_servers` da API e utiliza DataChannel para controles. Vídeo/áudio via `MediaStream` em `srcObject`, sem URL remota de mídia. Não foi encontrado WebSocket/EventSource no frontend. Não adicionar permissões genéricas `wss:`, `https:`, STUN/TURN ou túneis a `connect-src` por suposição. ICE não é fetch/WebSocket. |
| Cloudflare | `lib/networkDownload.ts` e `OwnerReviewPanel.tsx` usam `https://speed.cloudflare.com`; incluído em connect-src. Túneis da API são destino do proxy servidor, não origem conectada pelo navegador neste código. |
| Pagamento | `app/checkout/[id]/page.tsx`, `pay()`, usa API e navegação `window.location.href` para Checkout Pro. Nenhum SDK Stripe/MP ou iframe de pagamento encontrado. CSP form-action não controla essa navegação. Nenhum pagamento foi efetuado. |
| Streaming público | `PublicStream.tsx` emite iframe apenas para `player.twitch.tv` / `player.kick.com`; fornecedor `external` é link em nova aba. Essas são as duas origens de frame permitidas. |
| Imagens | `cover_url`/`avatar_url`/`banner_url` vêm de dados cadastrados. A candidata preserva self/data/blob/https:, como a política atual, para não quebrar imagens remotas ao promover. |

## Hipóteses e riscos em aberto

- Hosts de imagens em registros reais **não foram consultados**. Preservado `https:` somente em img-src por compatibilidade; restringir a hosts específicos depende de inventário futuro, não faz parte desta promoção. Isso mantém uma permissão ampla para imagens, sem ampliar script-src/connect-src.
- Código/dependências não comprovam configurações externas da Vercel (por exemplo, scripts injetados pelo painel/toolbar). Validar em homologação; não permitir domínios preventivamente.
- Somente com a flag de nonce ligada há SSR em todas as páginas, perda de otimização estática/cache CDN de HTML e possível aumento de TTFB, processamento e custo. Com a flag desligada o build deve preservar páginas estáticas. **Não houve teste de carga nem medição de custo/performance em produção**. Revisão de custo/TTFB é condição de ativação pelo coordenador.
- Hashes estáticos não autorizariam os payloads variáveis de hidratação; SRI experimental do Next não resolve sozinho todos os scripts inline. Preferido nonce por request, sem nonce fixo nem transformação do HTML em produção.
- Com `strict-dynamic`, browsers compatíveis ignoram `'self'` em script-src e confiam no nonce e nos scripts carregados por scripts confiáveis. Em browsers antigos, self é fallback. Não há unsafe-inline/unsafe-eval em scripts na candidata; handlers inline são negados explicitamente.
- Não se comprovou WebRTC real, relay TURN, Safari/iPhone, rede 5G, embeds externos ou fluxos autenticados completos. Nenhum console físico/produção foi acessado.

## Verificação local reproduzível

Base verificada: `1408071de5c22b68cd6e1e363ad47d0813c90b3c`.
Rodada R1: testes CSP/assinatura/proxy com flag off/on e gate do RootLayout: 9 aprovados.
Antes da correção, os três testes de regressão falharam (proxy off, connection off e HTTPS em imagens).
Lint e builds off/on aprovados com a flag explicitamente consistente conforme comandos abaixo.
No build off, `/termos`, `/privacidade`, `/politica-cancelamento` e `/como-funciona` constam no
prerender-manifest e na saída como estáticas. Chromium off confirmou ausência de candidata e nonce,
sem no-store nas páginas estáticas; Chromium on passou em Report-Only e enforcing local.
Histórico da entrega 0830b82: `npm test`: 173 testes, 150 aprovados, 23 falhas preexistentes. Snapshot da base, com os arquivos
do painel requeridos pelos testes: 170 testes, 147 aprovados, as mesmas 23 falhas.
São mocks desatualizados de `consoleConnectionText` / `videoOverlayText` e `admin/ConsoleHours`
em avSync, consoleTabs, controls, iceRecovery e playerVideoReady; não foram corrigidos fora do card.
O teste existente do proxy foi adaptado à nova importação/matcher, mantendo as assertivas de IP/cookie/assinatura.

Chromium local R1, nos três modos (off, Report-Only e enforcing local): zero violações inesperadas nas páginas públicas e guardas de autenticação
carregados com API simulada. Única violação intencional: `script-src-elem`, fonte `inline`, disposição `report`
com nonce/report-only ligado (script executou); disposição `enforce` com opt-in local (script bloqueado).
Nenhum resultado de fluxo autenticado, Safari/5G ou hardware real está implícito nesses resultados.

Na pasta `frontend`, com dependências do lockfile:

```powershell
npm run lint
node --test tests/csp.test.cjs tests/clientIp.test.cjs tests/clientIpProxy.test.cjs
$env:CSP_REPORT_ONLY_NONCE='0'
$env:CSP_ENFORCE='0'
npm run build:csp:browser
npm run test:csp:browser
$env:CSP_REPORT_ONLY_NONCE='1'
npm run build:csp:browser
npm run test:csp:browser
node tests/csp-browser.cjs --enforce
# Restaurar build local padrão ao concluir a amostra:
$env:CSP_REPORT_ONLY_NONCE='0'
npm run build
```

O build dedicado do teste usa Webpack somente para o contrato estrito de nonce em todas as tags.
O build padrão/produção continua Turbopack, que não gera violações CSP no cenário investigado
graças a `strict-dynamic`. Os builds compartilham `.next`: executar serialmente e restaurar
o build padrão ao final. Contexto e controle negativo: [csp-nonce.md](./csp-nonce.md).

O último comando testa **apenas o servidor de build local criado pelo script**, não altera ambiente/deploy.
O script recusa serviço já existente na porta 3026, inicia Next em 127.0.0.1, simula todas as chamadas de API,
bloqueia terceiros e encerra seu próprio servidor. Nunca recebe URL externa nem credenciais.
Os resultados ficam em `test-results/conf06-csp-off.json`, `conf06-csp-report.json` e `conf06-csp-enforce.json` (ignorados pelo git).
Assertivas: política antiga completa preservada, default sem candidata/nonce/no-store; no opt-in,
nonce novo por documento e nos scripts Next, sem violações inesperadas e injeção parser-inserted
reportada (Report-Only ligado) / bloqueada (enforcement ligado).
Uma injeção feita por appendChild de script confiável não serve como prova negativa por causa de strict-dynamic.

Páginas públicas: `/`, `/entrar`, `/jogos`. As rotas de checkout, sala de espera, chat de suporte e WebRTC
são carregadas anonimamente e terminam no login. **Isso cobre guardas/hidratação, não pagamento, chat ou streaming autenticado.**

## Roteiro complementar de QA (pendente)

Usar somente build local com backend isolado de teste e banco descartável, API_URL de loopback configurada
**antes do build**, pagamento simulado e dados fictícios. Ligar CSP_REPORT_ONLY_NONCE=1 no build e runtime
da amostra e manter CSP_ENFORCE ausente inicialmente.
Não reutilizar credenciais, banco, API ou console de produção; hardware real exige autorização expressa do owner.

1. Abrir DevTools e preservar apenas uma lista de diretiva/origem/disposição; não exportar HAR, cookies,
   URL completa de sessão, token ou amostra de script. Observar mensagens CSP durante toda a navegação.
2. Login de usuário fictício: entrar, hidratar, navegar via Link, voltar/recarregar e testar sessão expirada.
3. Catálogo: exibir capas/banners cadastrados no fixture, favorito, detalhes e iframes Twitch/Kick quando autorizados.
   Confirmar capas, avatares e banners HTTPS; a candidata preserva essa compatibilidade sem inventar hosts.
4. Checkout: reserva fictícia; abrir termos, teste de conexão e QR Pix simulado; testar ida/volta de checkout simulado.
   Não realizar cobrança real nem disparar teste pesado de rede sem autorização.
5. Sala de espera: atualizações da fila, transição para sessão e navegação cliente/refresh; abrir chat de suporte e enviar
   mensagem fictícia, anexar imagem sintética se disponível. Registrar violações junto da etapa.
6. WebRTC: fixture/peer local de teste autorizado, vídeo e áudio via srcObject, primeiro frame, DataChannel,
   reconexão e fullscreen. TURN real e console físico ficam pendentes até autorização/ambiente apropriado.
7. Repetir em modo opt-in local somente após resolver relatórios; validar que scripts inline não autorizados são bloqueados.
8. Owner: validar iPhone/Safari (áudio após gesto, fullscreen, retorno do checkout, navegação e reconexão),
   5G e relay TURN em ambiente autorizado, sem declarar sucesso de hardware a partir de simulações.

Condição de promoção: revisão independente, nenhuma violação inesperada nesses fluxos,
aceite de performance/custo e validações móveis exigidas. Nenhum endpoint de coleta é necessário para esse roteiro.

Referência técnica primária: [Next.js 15 — CSP, nonces e renderização dinâmica](https://nextjs.org/docs/15/app/guides/content-security-policy).

## MEL-0137 - middleware.ts migrado para proxy.ts

Next 16 renomeou a convencao: `src/middleware.ts` virou `src/proxy.ts` (funcao exportada `proxy`). O comportamento e identico (assinatura de IP em `/api`, matcher, CSP candidata atras de `CSP_REPORT_ONLY_NONCE`, `Cache-Control`). O proxy roda sempre em Node.js, entao `runtime: 'nodejs'` foi removido do `config` (o Next 16 falha o build se a opcao existir).

Referências oficiais: [Proxy e runtime Node.js](https://nextjs.org/docs/app/api-reference/file-conventions/proxy#runtime) e [codemod middleware-to-proxy](https://nextjs.org/docs/app/guides/upgrading/codemods#middleware-to-proxy). A renomeação segue a transformação oficial, sem alterar dependências.

Validação MEL-0137 em Next 16.5.1: build off/on, lint, tsc, 9 testes IP/CSP/proxy e 6 guardas e2e aprovados. Chromium local com flag off aprovou as 10 rotas. Com flag on, `tests/csp-browser.cjs:79` falha em `Next hydration scripts carry the response nonce`; a mesma falha foi reproduzida com o middleware original de `origin/main` (`b70ee12`), sem a migração. A ativação da candidata continua pendente dessa investigação independente; a flag permanece desligada por padrão.

## Card 533 — Etapa A: o que quebraria sem `unsafe-inline` em `script-src` (25/12/2026)

Base `967d6fc4`. Build local Turbopack (o mesmo tipo de produção) com `CSP_REPORT_ONLY_NONCE=1` e
`CSP_ENFORCE=1`, ou seja, a política candidata **aplicada**, com `report-uri` temporário para um coletor
em loopback (não versionado). Suíte e2e inteira no Chromium, APIs simuladas, sem backend real.

- 1.498 testes: 1.411 passaram, 6 pulados, 81 falharam.
- Violações de CSP coletadas: **nenhuma vinda das telas** (o único registro foi a sonda manual do coletor).
- As falhas foram rodadas de novo no build padrão (sem nonce): as mesmas falham (dependem de backend real)
  ou são instáveis nos dois modos (`card506-nivel1.spec.ts:108`, `card507-checkout.spec.ts:27`).
- `tests/csp-browser.cjs` (build Webpack) passou nos modos desligado, Report-Only e enforce.

Portanto, nos fluxos cobertos, nada quebra ao tirar `unsafe-inline` de `script-src` com nonce.
`style-src` mantém `unsafe-inline`: os atributos `style={}` do React não podem ser autorizados por nonce.

Não coberto: iframes Twitch/Kick reais, imagens de registros reais, `speed.cloudflare.com` real, vídeo
WebRTC com console/TURN reais, Mercado Pago real, Safari/iPhone e a toolbar/injeções da Vercel
(os previews estão desligados em `vercel.json`, então não houve preview). Custo/TTFB da renderização
dinâmica exigida pelo nonce não foi medido.

## Card 533 — SEC-04: cabeçalhos da API

`api.timedefora.com.br` precisa continuar acessível: é o destino do rewrite `/api/*` da Vercel
(`API_URL`), do webhook do Mercado Pago (`API_PUBLIC_URL`) e dos agentes. A API passou a enviar CSP
mínima (`default-src 'none'`) e `Permissions-Policy`; o roteamento não mudou.

Em `/api/*` pelo site, o cabeçalho da API **substitui** o CSP e o `Permissions-Policy` do Next
(verificado com `next start` e API simulada). Essas rotas só entregam JSON, mídia e downloads.

`GET /api/media` (sem arquivo) continua respondendo 307 para `https://api.timedefora.com.br/media/`:
é o redirecionamento de barra final do `StaticFiles`. O site não usa essa URL (só `/api/media/<arquivo>`),
e o host já é público no DNS. Não foi alterado.

## Card 533 — Etapa B: CSP sem `unsafe-inline` em `script-src` (26/12/2026)

Substitui, para as páginas do site, a política descrita no começo deste documento. Autorizada pelo dono.

| Rotas | `script-src` | Cache |
| --- | --- | --- |
| Estáticas (31) | `'self'` + hashes dos scripts inline daquela página | CDN, como antes |
| Dinâmicas (`/checkout/*`, `/jogar/*`, `/sessoes/[id]`, `/suporte/[id]`, `/admin/[section]`, `/admin/suporte/[id]`) | `'self'` + nonce por pedido + hashes do layout | já eram por pedido |
| `/jogos/[slug]` | **mantém `'unsafe-inline'`** | CDN (card 537) |
| 404, erro e demais | `'self'` + hashes da 404/erro | — |

`/jogos/[slug]` é gerada no primeiro acesso, com HTML próprio de cada jogo: não há hash no build e o nonce
a tiraria da CDN. É o que resta do SEC-02, junto de `style-src` (atributos `style={}` do React).

A CSP vale por documento carregado: navegação interna (`Link`, `router.push`) não a troca. Quem entra por
`/jogos/[slug]` **continua com `'unsafe-inline'` nas telas seguintes, inclusive o checkout** (o botão de reserva
usa `router.push`), até um carregamento completo (recarregar ou abrir o endereço direto). O checkout só fica
protegido por nonce quando é o primeiro documento carregado.

Como funciona: `npm run build` executa `scripts/csp-build.mjs` (duas passadas do `next build`); a primeira
gera o HTML, a segunda grava os hashes nos cabeçalhos. O build **falha** se o HTML mudar entre as passadas,
se faltar a 404 ou se um script do layout ficar fora da política padrão. Na Vercel o adaptador de build
move o HTML para `.next/output/functions` e a 404 para `.next/server/pages`; o coletor lê os três locais.
Atualização do Next ou da Vercel que mude esses caminhos derruba o build, não a produção.

Rotas dinâmicas novas precisam entrar em `DYNAMIC_PAGES` (`src/proxy.ts`); o teste
`tests/card533-csp-hash.test.cjs` falha se faltar. Script inline novo que varie por pedido em página
estática não é coberto.

**Página estática que vire ISR ou dinâmica** (`revalidate`, `force-dynamic`, `cookies()`, `headers()`, `connection()`)
deixa de ser coberta, e o build e o teste de rotas **não** falham por isso. No ISR o HTML regenerado pode divergir
dos hashes do build; na dinâmica sem `[parâmetro]` não há HTML no build nem nonce. Nos dois casos o navegador pode
bloquear a hidratação. Antes de mudar, tire a página dos hashes (inclua em `DYNAMIC_PAGES` para usar nonce, ou dê a
ela a política antiga como `/jogos/:slug`) e rode a verificação em navegador.

Voltar à política antiga: `CSP_HASHES=0` no build (novo deployment), ou reverter o PR.

Verificação em navegador (APIs simuladas): `npm run build && node tests/csp-hash-browser.cjs`; para um
preview, definir `CSP_BASE_URL` e `CSP_SHARE_URL`.
