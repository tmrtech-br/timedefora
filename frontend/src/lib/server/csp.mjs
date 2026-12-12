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
    // Remote covers are configurable data, not an audited host inventory.
    // Report unknown hosts before granting any additional image origin.
    "img-src 'self' data: blob:",
    "font-src 'self'",
    "connect-src 'self' https://speed.cloudflare.com",
    "media-src 'self' blob:",
    'frame-src https://player.twitch.tv https://player.kick.com',
    "object-src 'none'",
    "worker-src 'self'",
    "frame-ancestors 'none'",
    "base-uri 'self'",
    "form-action 'self'",
  ].join('; ');
}

/** An absent, misspelled or truthy-looking value never promotes enforcement. */
export function candidateHeaderName(flag, environment) {
  return flag === '1' && environment === 'production'
    ? 'Content-Security-Policy'
    : 'Content-Security-Policy-Report-Only';
}
