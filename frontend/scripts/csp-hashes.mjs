import { createHash } from 'node:crypto';
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

// Páginas sem endereço próprio (404/erro): os hashes delas entram na política padrão.
const FALLBACK = new Set(['/_not-found', '/_global-error']);

/** Hashes CSP dos <script> inline executáveis de um HTML (JSON-LD e scripts com src ficam de fora). */
export function inlineScriptHashes(html) {
  const hashes = new Set();
  for (const [, attributes, body] of html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/gi)) {
    if (/\ssrc\s*=/i.test(attributes) || /application\/(ld\+)?json/i.test(attributes)) continue;
    // O navegador normaliza quebras de linha antes de calcular o hash.
    hashes.add(`'sha256-${createHash('sha256').update(body.replace(/\r\n?/g, '\n')).digest('base64')}'`);
  }
  return [...hashes].sort();
}

export function collectInlineHashes(appDir) {
  const routes = {};
  const fallback = new Set();
  for (const file of readdirSync(appDir, { recursive: true })) {
    const name = String(file).replaceAll('\\', '/');
    if (!name.endsWith('.html')) continue;
    const route = name === 'index.html' ? '/' : `/${name.slice(0, -'.html'.length)}`;
    const hashes = inlineScriptHashes(readFileSync(join(appDir, name), 'utf8'));
    if (FALLBACK.has(route)) hashes.forEach(h => fallback.add(h));
    else routes[route] = hashes;
  }
  if (!fallback.size || !Object.keys(routes).length) {
    const seen = readdirSync(appDir, { recursive: true }).map(String).filter(f => /\.(html|body)$|^_(not|global)/.test(f));
    throw new Error(`CSP: HTML pré-renderizado não encontrado (rotas=${Object.keys(routes).length}, padrão=${fallback.size}, arquivos=${seen.slice(0, 40).join(',')})`);
  }
  return { fallback: [...fallback].sort(), routes };
}

/** Rotas cujo HTML final tem script inline sem hash na política gerada. */
export function uncoveredScripts(policy, actual) {
  const missing = (hashes, allowed) => hashes.some(h => !allowed?.includes(h));
  const routes = Object.keys(actual.routes).filter(r => missing(actual.routes[r], policy.routes[r]));
  if (missing(actual.fallback, policy.fallback)) routes.push('404/erro');
  return routes;
}
