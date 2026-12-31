const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const src = (rel) => path.join(__dirname, '../src', rel);
const context = { exports: {}, URL, require: (name) => (name === 'next/navigation' || name === './api' ? {} : require(name)) };
vm.runInNewContext(ts.transpileModule(fs.readFileSync(src('lib/auth.tsx'), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
}).outputText, context);
const { shouldRedirectToTerms } = context.exports;
const pending = { terms_pending: true, active_session: false, roles: ['client'] };

test('conta com aceite pendente vai ao aceite nas paginas comuns', () => {
  for (const route of ['/', '/jogos', '/jogos/gta-vi', '/favoritos', '/jogarx', '/streamerx']) {
    assert.equal(shouldRedirectToTerms(route, pending), true, route);
  }
});

test('rotas de sessao, pagamento, suporte, conta, portais e documentos ficam livres', () => {
  for (const route of ['/jogar/abc', '/sessoes', '/sessoes/abc', '/minhas-filas', '/checkout/abc', '/checkout/retorno',
    '/pagamentos', '/suporte', '/perfil', '/conta-excluida', '/termos', '/privacidade', '/politica-cancelamento',
    '/aceite-termos', '/mfa', '/verificar-email', '/proprietario', '/proprietario/termos', '/recebimentos', '/streamer',
    '/parceiro-streamer/confirmar']) {
    assert.equal(shouldRedirectToTerms(route, pending), false, route);
  }
});

test('nunca redireciona quem tem sessao ativa, a equipe, visitante ou conta em dia', () => {
  assert.equal(shouldRedirectToTerms('/', { ...pending, active_session: true }), false);
  for (const role of ['operator', 'admin', 'superadmin']) {
    assert.equal(shouldRedirectToTerms('/admin', { ...pending, roles: ['client', role] }), false, role);
  }
  assert.equal(shouldRedirectToTerms('/', null), false);
  assert.equal(shouldRedirectToTerms('/', { ...pending, terms_pending: false }), false);
});

test('tela de aceite oferece recusa com exclusao de conta e a reserva leva ao aceite', () => {
  const aceite = fs.readFileSync(src('app/aceite-termos/page.tsx'), 'utf8');
  assert.match(aceite, /Li e aceito/);
  assert.match(aceite, /Não concordo/);
  assert.match(aceite, /<AccountDeletion/);
  assert.doesNotMatch(aceite, /cadastro com Google/);
  const jogo = fs.readFileSync(src('app/jogos/[slug]/page.tsx'), 'utf8');
  assert.match(jogo, /terms_required[\s\S]{0,120}\/aceite-termos\?proximo=/);
});

test('redirecionamento reconsulta a sessao, guarda query e fragmento, e a tela envia o que mostrou', () => {
  const auth = fs.readFileSync(src('lib/auth.tsx'), 'utf8');
  assert.match(auth, /get<[^>]+>\('\/me\/session'\)\.then[\s\S]{0,120}shouldRedirectToTerms\(pathname, s\.user\)/);
  assert.match(auth, /encodeURIComponent\(pathname \+ search\)\}\$\{hash\}/);
  const aceite = fs.readFileSync(src('app/aceite-termos/page.tsx'), 'utf8');
  assert.match(aceite, /confirm_adult: confirmAdult, documents/);
  assert.match(aceite, /<Alert kind="info" inline>/);
});

test('documento que mudou desmarca as caixas antes de recarregar', () => {
  const aceite = fs.readFileSync(src('app/aceite-termos/page.tsx'), 'utf8');
  assert.match(aceite, /'outdated_terms'\) \{[\s\S]{0,120}setAcceptTerms\(false\);\s+setAcceptPrivacy\(false\);\s+reloadDocuments\(\);/);
});
