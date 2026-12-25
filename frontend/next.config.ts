import type { NextConfig } from 'next';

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
    ].join('; '),
  },
];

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
      { source: `/:area(${PRIVATE_AREAS})/:path*`, headers: privateHeaders },
      // Card 537: ícones mudam raramente. Sem nome versionado, por isso 1 semana e não "immutable".
      { source: '/assets/brand-icon.png', headers: iconCache },
      { source: '/icon.png', headers: iconCache },
      { source: '/apple-icon.png', headers: iconCache },
    ];
  },
};
export default nextConfig;
