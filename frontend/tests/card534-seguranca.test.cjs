// Card 534: HSTS, shells autenticados sem cache público, security.txt e links em nova aba.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync, readdirSync } = require('node:fs');
const { join } = require('node:path');

const root = join(__dirname, '..');
const read = (...p) => readFileSync(join(root, ...p), 'utf8');

const PRIVATE_ROUTES = [
  'aceite-termos', 'admin', 'configuracoes', 'favoritos', 'mfa', 'minhas-filas',
  'notificacoes', 'pagamentos', 'perfil', 'proprietario', 'sessoes',
];
const PUBLIC_PATHS = ['/', '/jogos', '/jogos/rocket-league', '/como-funciona', '/alugue-seu-console', '/termos',
  '/privacidade', '/politica-cancelamento', '/entrar', '/suporte', '/perfil-publico', '/admin.png'];

// Avalia o next.config.ts de verdade e aplica as regras de headers() a um caminho.
async function headersFor(path) {
  const ts = require('typescript');
  const { outputText } = ts.transpileModule(read('next.config.ts'), { compilerOptions: { module: ts.ModuleKind.CommonJS } });
  const module = { exports: {} };
  new Function('module', 'exports', 'require', outputText)(module, module.exports, require);
  const result = {};
  for (const rule of await module.exports.default.headers()) {
    // Só as duas formas de `source` usadas no projeto: `/:path*` e `/:area(a|b)/:path*`.
    const pattern = rule.source.replace(/\/:path\*$/, '(?:/.*)?').replace(/:area\(([^)]*)\)/, '(?:$1)');
    if (new RegExp(`^${pattern}$`).test(path)) for (const { key, value } of rule.headers) result[key] = value;
  }
  return result;
}

test('shells autenticados saem sem cache público e sem ACAO *', async () => {
  for (const route of PRIVATE_ROUTES) {
    for (const path of [`/${route}`, `/${route}/sub`]) {
      const headers = await headersFor(path);
      assert.equal(headers['Cache-Control'], 'private, no-store', path);
      assert.equal(headers['Access-Control-Allow-Origin'], 'https://timedefora.com.br', path);
      assert.equal(headers['X-Frame-Options'], 'DENY', path);
    }
  }
});

test('páginas públicas não recebem esses cabeçalhos nem viram renderização por requisição', async () => {
  for (const path of PUBLIC_PATHS) {
    const headers = await headersFor(path);
    assert.ok(!('Cache-Control' in headers) && !('Access-Control-Allow-Origin' in headers), path);
  }
  // force-dynamic em qualquer tela do menu volta a invocar função pela pré-busca dos links.
  for (const name of readdirSync(join(root, 'src', 'app'), { recursive: true })) {
    if (name.endsWith('.tsx')) assert.ok(!/force-dynamic/.test(read('src', 'app', name)), name);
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
