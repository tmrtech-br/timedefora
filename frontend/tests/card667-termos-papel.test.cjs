const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const src = (rel) => path.join(__dirname, '../src', rel);
const read = (rel) => fs.readFileSync(src(rel), 'utf8');
const helper = () => import('../src/lib/streamerPortal.mjs');

test('o menu do portal traz só o termo do papel que a pessoa tem, com a pendência de cada um', async () => {
  const { termMenuItems } = await helper();
  assert.deepEqual(termMenuItems({ streamer: true }).map((i) => [i.id, i.label]), [['termo-streamer', 'Termo do Streamer']]);
  assert.deepEqual(termMenuItems({ owner: true }).map((i) => [i.id, i.role]), [['termo-proprietario', 'owner']]);
  assert.deepEqual(termMenuItems({ owner: true, streamer: true, pending: { owner: true } }).map((i) => [i.id, i.pending]),
    [['termo-streamer', false], ['termo-proprietario', true]]);
  assert.deepEqual(termMenuItems({}), []);
});

test('o histórico público não lista os termos de papel', () => {
  const historico = read('components/PolicyHistory.tsx');
  assert.doesNotMatch(historico, /owner_terms|streamer_terms/);
});

test('o termo vem só da rota autenticada, com acesso negado, versões aceitas e data do aceite', () => {
  const term = read('components/RoleTerm.tsx');
  assert.match(term, /\/role-terms\/\$\{role\}/);
  assert.doesNotMatch(term, /\/policies\//);
  for (const text of [/role_terms_forbidden/, /Acesso restrito/, /Aceito por você em/, /O que mudou na versão/,
    /Você ainda não aceitou versões anteriores/, /Versão antiga: não vale mais/]) assert.match(term, text);
  for (const page of ['app/streamer/termo/page.tsx', 'app/proprietario/termo/page.tsx']) assert.match(read(page), /<RequireAuth>/);
});

test('com aceite pendente o termo segue no menu e a pendência de proprietário não fecha a parte de streamer', () => {
  assert.match(read('components/RestrictedPortal.tsx'), /termMenuItems[\s\S]*<RoleTerm/);
  assert.match(read('components/OwnerInventory.tsx'), /<RoleTerm/);
  assert.match(read('components/streamer/StreamerPortal.tsx'), /<RoleTerm/);
  assert.match(read('app/proprietario/page.tsx'), /ownerPending && streamer\.linked\?\.terms\.accepted_at[\s\S]{0,300}<StreamerPortal[\s\S]{0,200}ownerPending/);
});
