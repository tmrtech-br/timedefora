import { NextRequest, NextResponse } from 'next/server';
import { signedClientHeaders } from './lib/server/clientIp.mjs';

export function middleware(request: NextRequest) {
  const headers = signedClientHeaders(request.headers, process.env.TDF_CLIENT_IP_SECRET);
  // Encaminha apenas na requisição ao rewrite da API, sem expor no response.
  return NextResponse.next({ request: { headers } });
}

export const config = { matcher: '/api/:path*', runtime: 'nodejs' };
