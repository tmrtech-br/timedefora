// Card 534: HSTS, shells autenticados sem cache público, security.txt e links em nova aba.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { existsSync, readFileSync, readdirSync } = require('node:fs');
const { join } = require('node:path');

const root = join(__dirname, '..');
const read = (...p) => readFileSync(join(root, ...p), 'utf8');

const PRIVATE_ROUTES = [
  'aceite-termos', 'admin', 'configuracoes', 'favoritos', 'mfa', 'minhas-filas',
  'notificacoes', 'pagamentos', 'perfil', 'proprietario', 'sessoes',
];
const PUBLIC_ROUTES = ['', 'jogos', 'como-funciona', 'alugue-seu-console', 'termos', 'privacidade', 'politica-cancelamento'];

const layoutOf = (route) => join(root, 'src', 'app', route, 'layout.tsx');
const dynamic = /export const dynamic = 'force-dynamic'/;
// Arquivo com 'use client' não aceita a configuração de segmento.
const isForcedDynamic = (file) => {
  if (!existsSync(file)) return false;
  const source = readFileSync(file, 'utf8');
  return dynamic.test(source) && !/['"]use client['"]/.test(source);
};

test('áreas autenticadas são renderizadas por requisição (sem cache público nem ACAO *)', () => {
  for (const route of PRIVATE_ROUTES) assert.ok(isForcedDynamic(layoutOf(route)), route);
});

test('páginas públicas continuam estáticas (cacheadas na CDN)', () => {
  assert.ok(!dynamic.test(read('src', 'app', 'layout.tsx')), 'layout raiz');
  for (const route of PUBLIC_ROUTES) {
    for (const name of ['layout.tsx', 'page.tsx']) {
      const file = join(root, 'src', 'app', route, name);
      if (route && existsSync(file)) assert.ok(!dynamic.test(readFileSync(file, 'utf8')), `${route}/${name}`);
    }
  }
});

test('HSTS cobre subdomínios, sem preload', () => {
  const config = read('next.config.ts');
  assert.match(config, /'Strict-Transport-Security', value: 'max-age=63072000; includeSubDomains'/);
  assert.ok(!/preload'|; preload/.test(config));
});

test('security.txt publica o contato público da empresa', () => {
  const text = read('public', '.well-known', 'security.txt');
  assert.match(text, /^Contact: mailto:suporte@timedefora\.com\.br$/m);
  assert.match(text, /^Canonical: https:\/\/timedefora\.com\.br\/\.well-known\/security\.txt$/m);
  const expires = text.match(/^Expires: (\S+)$/m);
  assert.ok(expires && !Number.isNaN(Date.parse(expires[1])), 'Expires (RFC 9116)');
  assert.ok(!/\d{3}\.?\d{3}\.?\d{3}-?\d{2}/.test(text), 'sem CPF');
});

test('todo link em nova aba declara rel="noopener noreferrer"', () => {
  const missing = [];
  for (const name of readdirSync(join(root, 'src'), { recursive: true })) {
    if (!name.endsWith('.tsx')) continue;
    // Cada tag que abre nova aba; `=>` é consumido junto para não encerrar a tag num handler.
    for (const [tag] of read('src', name).matchAll(/<(?:a|Link)\b(?:=>|[^>])*?target="_blank"(?:=>|[^>])*>/g)) {
      if (!tag.includes('rel="noopener noreferrer"')) missing.push(`${name}: ${tag.slice(0, 80)}`);
    }
  }
  assert.deepEqual(missing, []);
});
