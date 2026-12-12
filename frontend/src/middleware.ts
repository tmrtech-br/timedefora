import { NextRequest, NextResponse } from 'next/server';
import { signedClientHeaders } from './lib/server/clientIp.mjs';
import { randomBytes } from 'node:crypto';
import { buildCandidateCsp, candidateHeaderName } from './lib/server/csp.mjs';

const nonceEnabled = process.env.CSP_REPORT_ONLY_NONCE === '1';

export function middleware(request: NextRequest) {
  if (request.nextUrl.pathname === '/api' || request.nextUrl.pathname.startsWith('/api/')) {
    const headers = signedClientHeaders(request.headers, process.env.TDF_CLIENT_IP_SECRET);
    // Encaminha apenas na requisição ao rewrite da API, sem expor no response.
    return NextResponse.next({ request: { headers } });
  }
  // Preserve the original page/cache behavior unless explicitly opted in.
  if (!nonceEnabled) return NextResponse.next();
  const policy = buildCandidateCsp(randomBytes(32).toString('base64'));
  const headers = new Headers(request.headers);
  // Next reads this request header to nonce its bootstrap/hydration scripts.
  // It is NOT the enforcing response header in the default rollout.
  headers.set('Content-Security-Policy', policy);
  headers.delete('Content-Security-Policy-Report-Only');
  const response = NextResponse.next({ request: { headers } });
  response.headers.set(candidateHeaderName(process.env.CSP_ENFORCE, process.env.NODE_ENV), policy);
  // Never cache HTML/RSC bearing a per-request nonce in a shared cache.
  response.headers.set('Cache-Control', 'private, no-store');
  return response;
}

export const config = {
  // Exclude known static resources, not arbitrary dotted paths (game slugs may contain dots).
  matcher: ['/api/:path*', '/((?!api/|_next/|assets/|catalogo/|favicon\\.ico$|robots\\.txt$|sitemap\\.xml$|logo\\.png$|icon\\.png$|apple-icon\\.png$|twitch\\.svg$|kick\\.svg$|google\\.svg$|discord\\.svg$|googlecd0a2b7597fb2dc8\\.html$).*)'],
  runtime: 'nodejs',
};
