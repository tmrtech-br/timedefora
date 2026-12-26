// Card 533 etapa B: build sem 'unsafe-inline' em script-src nas páginas estáticas, sem nonce.
// Duas passadas: a 1ª gera o HTML, a 2ª grava nos cabeçalhos os hashes dos scripts inline desse HTML.
// Se a 2ª gerar um HTML diferente, o build FALHA (nunca publica uma CSP que quebraria a tela).
// Desligar (voltar à CSP antiga): CSP_HASHES=0 no build.
import { spawnSync } from 'node:child_process';
import { createRequire } from 'node:module';
import { randomUUID } from 'node:crypto';
import { rmSync, writeFileSync } from 'node:fs';
import { collectInlineHashes, uncoveredScripts } from './csp-hashes.mjs';

const next = createRequire(import.meta.url).resolve('next/dist/bin/next');
const FILE = '.csp-hashes.json';
const APP = '.next/server/app';
const buildId = randomUUID();

function build(env) {
  const run = spawnSync(process.execPath, [next, 'build'], { stdio: 'inherit', env: { ...process.env, ...env } });
  if (run.status !== 0) process.exit(run.status ?? 1);
}

rmSync(FILE, { force: true });
// A CSP por nonce em todas as páginas (conf06) não gera HTML estático: segue no build simples.
if (process.env.CSP_HASHES === '0' || process.env.CSP_REPORT_ONLY_NONCE === '1') {
  build({ CSP_HASHES: '0' });
} else {
  build({ CSP_HASHES: '0', CSP_BUILD_ID: buildId });
  // DIAGNOSTICO TEMPORARIO
  console.log('NEXT env:', Object.keys(process.env).filter(k => /^(NEXT|NOW|__NEXT)/.test(k)).join(' '));
  console.log('html:', (await import('node:fs')).readdirSync('.next', { recursive: true }).map(String).filter(f => /\.(html|rsc|body)$|prerender-manifest/.test(f)).slice(0, 80).join(' '));
  const hashes = collectInlineHashes(APP);
  writeFileSync(FILE, JSON.stringify(hashes));
  build({ CSP_HASHES: '1', CSP_BUILD_ID: buildId });
  const missing = uncoveredScripts(hashes, collectInlineHashes(APP));
  if (missing.length) {
    console.error(`CSP: o HTML mudou entre as duas passadas; sem hash para: ${missing.join(', ')}`);
    process.exit(1);
  }
  console.log(`CSP: ${Object.keys(hashes.routes).length} páginas estáticas com hashes.`);
}
