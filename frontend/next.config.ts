import type { NextConfig } from 'next';
import { readFileSync } from 'node:fs';

// O navegador fala apenas com o próprio domínio (/api/*); o Next encaminha para a API FastAPI.
// Assim os cookies de sessão são first-party (HttpOnly, SameSite=Lax) e não há CORS no navegador.
const API_URL = process.env.API_URL || 'http://localhost:8000';

const securityHeaders = [
  // Sem preload: a lista dos navegadores é praticamente irreversível.
  { key: 'Strict-Transport-Security', value: 'max-age=63072000; includeSubDomains' },
  { key: 'X-Content-Type-Options', value: 'nosniff' },
  { key: 'Referrer-Policy', value: 'strict-origin-when-cross-origin' },
  { key: 'X-Frame-Options', value: 'DENY' },
  { key: 'Permissions-Policy', value: 'camera=(), microphone=(), geolocation=(), gamepad=(self), fullscreen=(self)' },
  {
    key: 'Content-Security-Policy',
    value: [
      "default-src 'self'",
      "script-src 'self' 'unsafe-inline'" + (process.env.NODE_ENV === 'development' ? " 'unsafe-eval'" : ''),
      "style-src 'self' 'unsafe-inline'",
      "img-src 'self' data: blob: https:",
      "font-src 'self'",
      // speed.cloudflare.com: teste de velocidade da internet do proprietário (aba Teste do cadastro de console).
      "connect-src 'self' https://speed.cloudflare.com",
      'frame-src https://player.twitch.tv https://player.kick.com',
      "frame-ancestors 'none'",
      "base-uri 'self'",
      "form-action 'self'",
      'report-uri http://127.0.0.1:3999/r',
    ].join('; '),
  },
];

// Card 533 etapa B: `npm run build` (scripts/csp-build.mjs) grava os hashes dos scripts inline de cada página
// estática e liga CSP_HASHES=1. Sem isso (dev, build simples) vale a política acima.
type Hashes = { fallback: string[]; routes: Record<string, string[]> };
const hashes: Hashes | null = process.env.CSP_HASHES === '1' ? JSON.parse(readFileSync('.csp-hashes.json', 'utf8')) : null;

const legacyCsp = securityHeaders[securityHeaders.length - 1].value;
const hashedCsp = (allowed: string[]) =>
  legacyCsp.replace("script-src 'self' 'unsafe-inline'", `script-src 'self' ${allowed.join(' ')}; script-src-attr 'none'; object-src 'none'`);
const cspRule = (source: string, value: string) => ({ source, headers: [{ key: 'Content-Security-Policy', value }] });

// A última regra que casa vence: padrão (404/erro e rotas dinâmicas, que o proxy.ts troca por nonce),
// depois cada página estática. /jogos/:slug é gerada no primeiro acesso, com HTML próprio de cada jogo:
// não há hash possível no build, então mantém a política antiga para continuar na CDN.
const cspRules = hashes ? [
  cspRule('/:path*', hashedCsp(hashes.fallback)),
  ...Object.entries(hashes.routes).map(([route, allowed]) => cspRule(route, hashedCsp(allowed))),
  cspRule('/jogos/:slug', legacyCsp),
] : [];

const iconCache = [{ key: 'Cache-Control', value: 'public, max-age=604800, stale-while-revalidate=86400' }];

// Áreas autenticadas (card 534): o shell segue estático na CDN, sem cache no navegador/proxy e sem o
// Access-Control-Allow-Origin "*" que a Vercel põe em arquivos estáticos. Nada de force-dynamic aqui:
// a pré-busca dos links do menu invocaria função a cada página pública.
const PRIVATE_AREAS = 'aceite-termos|admin|configuracoes|favoritos|mfa|minhas-filas|notificacoes|pagamentos|perfil|proprietario|sessoes';
const privateHeaders = [
  { key: 'Cache-Control', value: 'private, no-store' },
  { key: 'Access-Control-Allow-Origin', value: 'https://timedefora.com.br' },
];

const nextConfig: NextConfig = {
  poweredByHeader: false,
  // O mesmo id nas duas passadas do build mantém o HTML idêntico (os hashes dependem disso).
  generateBuildId: () => process.env.CSP_BUILD_ID || null,
  // Embutido no proxy.ts: liga o nonce das rotas dinâmicas e libera o script inline do layout nelas.
  env: { CSP_DEFAULT_HASHES: hashes ? hashes.fallback.join(' ') : '' },
  // O proxy /api corta em 30 s por padrão; o teste de conexão do painel espera o console até 60 s.
  experimental: { proxyTimeout: 90_000 },
  // A página de planos foi retirada: quem tiver o endereço salvo cai no catálogo.
  async redirects() {
    return [{ source: '/planos', destination: '/jogos', permanent: false }];
  },
  async rewrites() {
    return [{ source: '/api/:path*', destination: `${API_URL}/:path*` }];
  },
  async headers() {
    return [
      { source: '/:path*', headers: securityHeaders },
      ...cspRules,
      { source: `/:area(${PRIVATE_AREAS})/:path*`, headers: privateHeaders },
      // Card 537: ícones mudam raramente. Sem nome versionado, por isso 1 semana e não "immutable".
      { source: '/assets/brand-icon.png', headers: iconCache },
      { source: '/icon.png', headers: iconCache },
      { source: '/apple-icon.png', headers: iconCache },
    ];
  },
};
export default nextConfig;
