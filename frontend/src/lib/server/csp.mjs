/** Candidate only: no reporting endpoint or script samples (no PII collection). */
export function buildCandidateCsp(nonce) {
  if (typeof nonce !== 'string' || !/^[A-Za-z0-9+/]{22,}={0,2}$/.test(nonce)) {
    throw new TypeError('Invalid CSP nonce');
  }
  return [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'`,
    "script-src-attr 'none'",
    // React style={} and dynamic CSS variables cannot be authorized by a nonce.
    "style-src 'self' 'unsafe-inline'",
    // Remote covers/avatars/banners are configurable; preserve HTTPS support.
    "img-src 'self' data: blob: https:",
    "font-src 'self'",
    "connect-src 'self' https://speed.cloudflare.com",
    "media-src 'self' blob:",
    'frame-src https://player.twitch.tv https://player.kick.com',
    "object-src 'none'",
    "worker-src 'self'",
    "frame-ancestors 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    'report-uri http://127.0.0.1:3999/r',
  ].join('; ');
}

/** Card 533: política aplicada nas rotas dinâmicas (nonce nos scripts do Next, hash no script do layout). */
export function buildDynamicPageCsp(nonce, hashes) {
  return buildCandidateCsp(nonce)
    .replace(" 'strict-dynamic'", ` ${hashes}`);
}

/** An absent, misspelled or truthy-looking value never promotes enforcement. */
export function candidateHeaderName(flag, environment) {
  return flag === '1' && environment === 'production'
    ? 'Content-Security-Policy'
    : 'Content-Security-Policy-Report-Only';
}
