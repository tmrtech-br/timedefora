// Card 537: cache público (ícones e rotas anônimas do catálogo) convive com os cabeçalhos privados do card 534.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');

const root = join(__dirname, '..');
const read = (...p) => readFileSync(join(root, ...p), 'utf8');

function config() {
  const ts = require('typescript');
  const { outputText } = ts.transpileModule(read('next.config.ts'), { compilerOptions: { module: ts.ModuleKind.CommonJS } });
  const module = { exports: {} };
  new Function('module', 'exports', 'require', outputText)(module, module.exports, require);
  return module.exports.default;
}

test('ícones têm cache público de 1 semana e nenhuma outra regra define Cache-Control neles', async () => {
  const rules = await config().headers();
  for (const source of ['/assets/brand-icon.png', '/icon.png', '/apple-icon.png']) {
    const own = rules.filter((r) => r.source === source);
    assert.equal(own.length, 1, source);
    assert.equal(own[0].headers[0].value, 'public, max-age=604800, stale-while-revalidate=86400');
  }
  // Regras privadas só alcançam as áreas autenticadas; a global não mexe em cache.
  for (const rule of rules.filter((r) => r.headers.some((h) => h.value === 'private, no-store'))) {
    assert.ok(rule.source.startsWith('/:area('), rule.source);
    assert.ok(!/\b(api|assets|jogos|icon)\b/.test(rule.source), rule.source);
  }
  const global = rules.find((r) => r.source === '/:path*');
  assert.ok(!global.headers.some((h) => h.key === 'Cache-Control'));
});

test('CDN nos rewrites só é liberada em lista, filtros e features', () => {
  const rules = JSON.parse(read('vercel.json')).headers;
  assert.deepEqual(rules.map((r) => r.source), ['/api/(catalog/games|catalog/filters|features)']);
  const match = new RegExp(`^${rules[0].source}$`);
  for (const path of ['/api/catalog/games', '/api/catalog/filters', '/api/features']) assert.ok(match.test(path), path);
  for (const path of ['/api/catalog/home', '/api/catalog/games/gta-vi', '/api/me/session', '/api/maintenance']) {
    assert.ok(!match.test(path), path);
  }
});
