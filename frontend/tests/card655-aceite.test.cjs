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
const { shouldRedirectToTerms, isRestricted } = context.exports;
const pending = { terms_pending: true, active_session: false, roles: ['client'], has_password: true };
const read = (rel) => fs.readFileSync(src(rel), 'utf8');

test('sem aceite, o site inteiro leva ao aceite, inclusive reservas, pagamento, conta e portais', () => {
  for (const route of ['/', '/jogos', '/jogos/gta-vi', '/favoritos', '/jogarx', '/sessoes', '/sessoes/abc', '/minhas-filas',
    '/checkout/abc', '/pagamentos', '/notificacoes', '/perfil', '/configuracoes', '/proprietario', '/proprietario/termos',
    '/recebimentos', '/streamer', '/parceiro-streamer/confirmar']) {
    assert.equal(shouldRedirectToTerms(route, pending), true, route);
  }
});

test('ficam abertos o aceite, os documentos, o suporte, a entrada na conta e a tela de jogo', () => {
  for (const route of ['/aceite-termos', '/termos', '/privacidade', '/politica-cancelamento', '/suporte', '/jogar/abc',
    '/conta-excluida', '/entrar', '/mfa', '/verificar-email', '/recuperar-senha', '/redefinir-senha']) {
    assert.equal(shouldRedirectToTerms(route, pending), false, route);
  }
  // Conta só Google precisa criar uma senha para conseguir excluir a conta.
  assert.equal(shouldRedirectToTerms('/perfil', { ...pending, has_password: false }), false);
});

test('nunca restringe quem tem sessao em andamento, a equipe, visitante ou conta em dia', () => {
  assert.equal(isRestricted(pending), true);
  assert.equal(shouldRedirectToTerms('/', { ...pending, active_session: true }), false);
  assert.equal(isRestricted({ ...pending, active_session: true }), false);
  for (const role of ['operator', 'admin', 'superadmin']) {
    assert.equal(shouldRedirectToTerms('/admin', { ...pending, roles: ['client', role] }), false, role);
  }
  assert.equal(shouldRedirectToTerms('/', null), false);
  assert.equal(shouldRedirectToTerms('/', { ...pending, terms_pending: false }), false);
});

test('jogador aceita os tres documentos com um botao, sem recusa', () => {
  const aceite = read('app/aceite-termos/page.tsx');
  assert.match(aceite, /declaro ter 18 anos ou mais e aceito os/);
  for (const link of ['/termos', '/privacidade', '/politica-cancelamento']) assert.ok(aceite.includes(`href="${link}"`), link);
  assert.match(aceite, /accept_terms: true, accept_privacy: true, confirm_adult: true, documents/);
  assert.match(aceite, /<RestrictedRights \/>/);
  assert.doesNotMatch(aceite, /Não concordo|role="switch"|type="password"/);
  const direitos = read('components/RestrictedRights.tsx');
  for (const item of [/href="\/suporte"/, /assunto=reembolso/, /<AccountDeletion restricted/, /Sair da conta/]) assert.match(direitos, item);
});

test('proprietario e streamer ficam com o portal fechado e sem opcao de adiar', () => {
  assert.match(read('app/proprietario/page.tsx'), /is_owner && !terms\.data\.accepted_at\) return <RestrictedPortal portal="owner"/);
  assert.match(read('app/streamer/page.tsx'), /<RestrictedPortal portal="streamer"/);
  assert.match(read('app/recebimentos/page.tsx'), /<RestrictedPortal portal="owner"[\s\S]*<RestrictedPortal portal="streamer"/);
  assert.doesNotMatch(read('components/owner/OwnerEnrollment.tsx'), /Não aceitar agora/);
  assert.match(read('components/ImpedimentList.tsx'), /supportOnly\) guide = .*actions: \[SUPPORT\]/);
});

test('recusa do servidor leva ao aceite; o redirecionamento reconsulta a sessao e guarda query e fragmento', () => {
  assert.match(read('lib/api.ts'), /'terms_required'[\s\S]{0,120}timedefora:terms-required/);
  const auth = read('lib/auth.tsx');
  assert.match(auth, /addEventListener\('timedefora:terms-required'/);
  assert.match(auth, /get<[^>]+>\('\/me\/session'\)\.then[\s\S]{0,120}shouldRedirectToTerms\(pathname, s\.user\)/);
  assert.match(auth, /encodeURIComponent\(pathname \+ search\)\}\$\{hash\}/);
  assert.match(read('app/jogos/[slug]/page.tsx'), /terms_required[\s\S]{0,120}\/aceite-termos\?proximo=/);
});

test('historico publico: aberto sem aceite, no rodape e com os cinco documentos; o que mudou aparece no aceite', () => {
  assert.equal(shouldRedirectToTerms('/historico-termos', pending), false);
  assert.match(read('components/AppShell.tsx'), /href="\/historico-termos"/);
  const historico = read('components/PolicyHistory.tsx');
  for (const kind of ['terms', 'privacy', 'cancellation', 'owner_terms', 'streamer_terms']) assert.ok(historico.includes(`['${kind}',`), kind);
  assert.match(historico, /Versão antiga: não vale mais/);
  assert.match(read('app/aceite-termos/page.tsx'), /O que mudou[\s\S]{0,120}terms_changes\.map/);
});
