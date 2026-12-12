# CONF-06 — rollout da CSP

## Estado e limites

Por padrão a CSP **enforcing original de `next.config.ts` permanece integralmente igual**.
O middleware acrescenta a política candidata em `Content-Security-Policy-Report-Only`.
Isso não bloqueia conteúdo adicional e **ainda não elimina o risco de scripts inline da política antiga**.
Não há report-uri, report-to, endpoint de coleta, amostras de script, persistência de relatórios de usuários ou serviço externo novo.
As violações são observadas no navegador. O teste local salva apenas diretiva, origem (sem caminho/query) e disposição.

`CSP_ENFORCE` é uma variável **do servidor**, ausente/desligada por padrão. Apenas o valor exato `1`
com `NODE_ENV=production` promove a candidata para o header enforcing nas páginas.
Valores `true`, `yes`, `0`, vazio e ausência mantêm Report-Only. Em desenvolvimento nunca promove
(o HMR pode usar eval e gerar relatórios; a candidata não permite eval em nenhum ambiente).
Não ativar em produção antes de revisão independente, inventário das imagens e QA abaixo.
A retirada de `CSP_ENFORCE=1` retorna à política antiga; não há promoção automática.
`next.config.ts` não foi alterado. APIs/assets continuam com os headers antigos; o nonce é para documentos/RSC.

## Fatos confirmados no código

| Recurso | Evidência / consequência |
| --- | --- |
| Next 15.5.29, React 19 | Versão instalada pelo lockfile; bootstrap e hidratação inline exigem nonce. `middleware.ts` usa 32 bytes aleatórios por request, sobrescreve a CSP de entrada e encaminha a candidata ao renderer. O header de request não impõe enforcement no browser. |
| Renderização | `app/layout.tsx`, `RootLayout`, aguarda `connection()`; o nonce não pode vir de HTML pré-renderizado. Resposta privada/no-store evita reaproveitamento em cache compartilhado. |
| Estilos | `AuthCard.tsx`, `AiAssistant.tsx`, `GameCard.tsx`, gráficos e diversas páginas usam `style={}` e variáveis CSS dinâmicas. Nonce em `<style>` não autoriza esses atributos. Mantido `style-src 'self' 'unsafe-inline'`; CSS e fontes Poppins são locais (`app/layout.tsx`). Não há Tailwind, styled-jsx explícito, `next/script`, Vercel Analytics ou Speed Insights no código/dependências pesquisados. |
| Scripts próprios | `app/page.tsx` contém JSON-LD inerte (`application/ld+json`), sem código executável. Não gerou violação no Chromium local. Scripts executáveis gerados pelo Next recebem nonce automaticamente, verificados no HTML servido. |
| API e cookies | `lib/api.ts`, `api()`, usa `/api` com credenciais same-origin; `next.config.ts` faz o rewrite para `API_URL`. A assinatura de IP em `/api` permanece na função existente `signedClientHeaders()`. |
| WebRTC | `ConsoleVideo.tsx`, `call()`, faz fetch de config/offer/ICE em `/api/sessions/...`; `RTCPeerConnection` recebe `ice_servers` da API e utiliza DataChannel para controles. Vídeo/áudio via `MediaStream` em `srcObject`, sem URL remota de mídia. Não foi encontrado WebSocket/EventSource no frontend. Não adicionar permissões genéricas `wss:`, `https:`, STUN/TURN ou túneis a `connect-src` por suposição. ICE não é fetch/WebSocket. |
| Cloudflare | `lib/networkDownload.ts` e `OwnerReviewPanel.tsx` usam `https://speed.cloudflare.com`; incluído em connect-src. Túneis da API são destino do proxy servidor, não origem conectada pelo navegador neste código. |
| Pagamento | `app/checkout/[id]/page.tsx`, `pay()`, usa API e navegação `window.location.href` para Checkout Pro. Nenhum SDK Stripe/MP ou iframe de pagamento encontrado. CSP form-action não controla essa navegação. Nenhum pagamento foi efetuado. |
| Streaming público | `PublicStream.tsx` emite iframe apenas para `player.twitch.tv` / `player.kick.com`; fornecedor `external` é link em nova aba. Essas são as duas origens de frame permitidas. |
| Imagens | `cover_url`/`banner_url` vêm de dados cadastrados e são usados em imagens/backgrounds. O código não oferece inventário comprovado de hosts. A candidata começa com self/data/blob; a enforcing antiga continua permitindo HTTPS. |

## Hipóteses e riscos em aberto

- Hosts de imagens em registros reais **não foram consultados**. IGDB/RAWG como fonte de títulos não prova host de imagens; nenhum CDN foi autorizado por inferência. Imagens externas devem reportar violação e ter suas origens auditadas antes de promoção.
- Código/dependências não comprovam configurações externas da Vercel (por exemplo, scripts injetados pelo painel/toolbar). Validar em homologação; não permitir domínios preventivamente.
- Nonce exige SSR em todas as páginas: perde otimização estática/cache CDN de HTML, pode aumentar TTFB, processamento e custo. O build confirmou páginas dinâmicas; **não houve teste de carga nem medição de custo/performance em produção**. Revisão de custo/TTFB é condição de promoção/publicação pelo coordenador.
- Hashes estáticos não autorizariam os payloads variáveis de hidratação; SRI experimental do Next não resolve sozinho todos os scripts inline. Preferido nonce por request, sem nonce fixo nem transformação do HTML em produção.
- Com `strict-dynamic`, browsers compatíveis ignoram `'self'` em script-src e confiam no nonce e nos scripts carregados por scripts confiáveis. Em browsers antigos, self é fallback. Não há unsafe-inline/unsafe-eval em scripts na candidata; handlers inline são negados explicitamente.
- Não se comprovou WebRTC real, relay TURN, Safari/iPhone, rede 5G, embeds externos ou fluxos autenticados completos. Nenhum console físico/produção foi acessado.

## Verificação local reproduzível

Base verificada: `1408071de5c22b68cd6e1e363ad47d0813c90b3c`.
`npm run lint` e `npm run build`: aprovados. Testes de CSP/assinatura/middleware: 7 aprovados.
`npm test`: 173 testes, 150 aprovados, 23 falhas preexistentes. Snapshot do HEAD, com os arquivos
do painel requeridos pelos testes: 170 testes, 147 aprovados, as mesmas 23 falhas.
São mocks desatualizados de `consoleConnectionText` / `videoOverlayText` e `admin/ConsoleHours`
em avSync, consoleTabs, controls, iceRecovery e playerVideoReady; não foram corrigidos fora do card.
O teste existente do middleware foi adaptado à nova importação/matcher, mantendo as assertivas de IP/cookie/assinatura.

Chromium local, ambos os modos: zero violações inesperadas nas páginas públicas e guardas de autenticação
carregados com API simulada. Única violação intencional: `script-src-elem`, fonte `inline`, disposição `report`
no padrão (script executou); disposição `enforce` com opt-in local (script bloqueado).
Nenhum resultado de fluxo autenticado, Safari/5G ou hardware real está implícito nesses resultados.

Na pasta `frontend`, com dependências do lockfile:

```powershell
npm run lint
npm test
npm run build
npm run test:csp:browser
node tests/csp-browser.cjs --enforce
```

O último comando testa **apenas o servidor de build local criado pelo script**, não altera ambiente/deploy.
O script recusa serviço já existente na porta 3026, inicia Next em 127.0.0.1, simula todas as chamadas de API,
bloqueia terceiros e encerra seu próprio servidor. Nunca recebe URL externa nem credenciais.
Os resultados ficam em `test-results/conf06-csp-report.json` e `conf06-csp-enforce.json` (ignorados pelo git).
Assertivas: política antiga completa preservada por padrão, nonce novo por documento, nonce nos scripts Next,
sem violações inesperadas e injeção parser-inserted reportada (default) / bloqueada (opt-in).
Uma injeção feita por appendChild de script confiável não serve como prova negativa por causa de strict-dynamic.

Páginas públicas: `/`, `/entrar`, `/jogos`. As rotas de checkout, sala de espera, chat de suporte e WebRTC
são carregadas anonimamente e terminam no login. **Isso cobre guardas/hidratação, não pagamento, chat ou streaming autenticado.**

## Roteiro complementar de QA (pendente)

Usar somente build local com backend isolado de teste e banco descartável, API_URL de loopback configurada
**antes do build**, pagamento simulado e dados fictícios. Manter CSP_ENFORCE ausente inicialmente.
Não reutilizar credenciais, banco, API ou console de produção; hardware real exige autorização expressa do owner.

1. Abrir DevTools e preservar apenas uma lista de diretiva/origem/disposição; não exportar HAR, cookies,
   URL completa de sessão, token ou amostra de script. Observar mensagens CSP durante toda a navegação.
2. Login de usuário fictício: entrar, hidratar, navegar via Link, voltar/recarregar e testar sessão expirada.
3. Catálogo: exibir capas/banners cadastrados no fixture, favorito, detalhes e iframes Twitch/Kick quando autorizados.
   Identificar hosts reais de imagem ausentes; restringir por origem auditada, não usar `https:` genérico.
4. Checkout: reserva fictícia; abrir termos, teste de conexão e QR Pix simulado; testar ida/volta de checkout simulado.
   Não realizar cobrança real nem disparar teste pesado de rede sem autorização.
5. Sala de espera: atualizações da fila, transição para sessão e navegação cliente/refresh; abrir chat de suporte e enviar
   mensagem fictícia, anexar imagem sintética se disponível. Registrar violações junto da etapa.
6. WebRTC: fixture/peer local de teste autorizado, vídeo e áudio via srcObject, primeiro frame, DataChannel,
   reconexão e fullscreen. TURN real e console físico ficam pendentes até autorização/ambiente apropriado.
7. Repetir em modo opt-in local somente após resolver relatórios; validar que scripts inline não autorizados são bloqueados.
8. Owner: validar iPhone/Safari (áudio após gesto, fullscreen, retorno do checkout, navegação e reconexão),
   5G e relay TURN em ambiente autorizado, sem declarar sucesso de hardware a partir de simulações.

Condição de promoção: revisão independente, origens auditadas, nenhuma violação inesperada nesses fluxos,
aceite de performance/custo e validações móveis exigidas. Nenhum endpoint de coleta é necessário para esse roteiro.

Referência técnica primária: [Next.js 15 — CSP, nonces e renderização dinâmica](https://nextjs.org/docs/15/app/guides/content-security-policy).
