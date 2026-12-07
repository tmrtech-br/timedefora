import { createHmac } from 'node:crypto';
import { isIP } from 'node:net';

/**
 * Somente no servidor. A Vercel sobrescreve os headers de origem na entrada.
 * @param {Headers} incoming
 * @param {string | undefined} secret
 * @param {number} now Epoch em segundos.
 */
export function signedClientHeaders(incoming, secret, now = Math.floor(Date.now() / 1000)) {
  const headers = new Headers(incoming);
  for (const name of [...headers.keys()]) {
    if (name.startsWith('x-tdf-')) headers.delete(name);
  }
  if (!secret) return headers;

  const forwarded = incoming.get('x-vercel-forwarded-for') || incoming.get('x-forwarded-for') || '';
  const ip = forwarded.split(',')[0].trim();
  // Endereços com zone ID não identificam um cliente público e não são portáveis.
  if (!isIP(ip) || ip.includes('%')) return headers;
  const ts = String(now);
  const signature = createHmac('sha256', secret).update(`${ip}|${ts}`).digest('hex');
  headers.set('x-tdf-client-ip', ip);
  headers.set('x-tdf-client-ts', ts);
  headers.set('x-tdf-client-sig', signature);
  return headers;
}
