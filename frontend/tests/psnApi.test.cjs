const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

test('429 espera Retry-After por conta e operação', async () => {
  const src = fs.readFileSync(path.join(__dirname, '../src/lib/api.ts'), 'utf8');
  const limitedPath = '/admin/psn-accounts/a/app-link/start';
  const requests = [];
  let now = 10_000;
  const context = {
    exports: {}, Headers, AbortSignal, Date: { now: () => now },
    fetch: async (url) => {
      requests.push(url);
      if (requests.length === 1) {
        return new Response('<html>Limite</html>', { status: 429, headers: { 'Retry-After': '120' } });
      }
      return Response.json({ ok: true });
    },
  };
  vm.runInNewContext(ts.transpileModule(src, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText, context);
  const { post, get } = context.exports;
  await assert.rejects(post(limitedPath), { status: 429 });
  await assert.rejects(post(limitedPath + '?attempt=2'), { status: 429 });
  assert.equal((await post('/admin/psn-accounts/b/app-link/start')).ok, true);
  assert.equal((await post('/admin/psn-accounts/a/app-link/confirm')).ok, true);
  assert.equal((await get('/admin/psn-accounts/a/app-link/state?action=link')).ok, true);
  now += 120_000;
  assert.equal((await post(limitedPath)).ok, true);
  assert.deepEqual(requests, [
    '/api' + limitedPath,
    '/api/admin/psn-accounts/b/app-link/start',
    '/api/admin/psn-accounts/a/app-link/confirm',
    '/api/admin/psn-accounts/a/app-link/state?action=link',
    '/api' + limitedPath,
  ]);
});
