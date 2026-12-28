// Card 594: detalhe do jogo só usa ?part=public quando /me/session confirmou não autenticado (401 ou authenticated: false).
// Em erro diferente de 401 (500, rede, resposta incompleta), não cai em ?part=public nem exibe favorito/aceite falsos.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const readSrc = (rel) => fs.readFileSync(path.join(__dirname, '..', 'src', rel), 'utf8');

function loadAuthModule() {
  const apiCode = ts.transpileModule(readSrc('lib/api.ts'), {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, esModuleInterop: true },
  }).outputText;
  const apiCtx = {
    exports: {},
    module: { exports: {} },
    window: {},
    document: { cookie: '' },
    Headers,
    AbortController,
    AbortSignal,
    Date,
    fetch: () => Promise.reject(new Error('unexpected fetch')),
  };
  apiCtx.module.exports = apiCtx.exports;
  vm.runInNewContext(apiCode, apiCtx);
  const apiModule = apiCtx.module.exports;

  const React = require('react');
  const authCode = ts.transpileModule(readSrc('lib/auth.tsx'), {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText;
  const authCtx = {
    exports: {},
    module: { exports: {} },
    require: (name) => {
      if (name === 'react') return React;
      if (name === 'react/jsx-runtime') return require('react/jsx-runtime');
      if (name === 'next/navigation') return { usePathname: () => '/', useRouter: () => ({ replace: () => {} }) };
      if (name === './api') return apiModule;
      throw new Error(`Import inesperado: ${name}`);
    },
  };
  authCtx.module.exports = authCtx.exports;
  vm.runInNewContext(authCode, authCtx);
  return { auth: authCtx.module.exports, api: apiModule };
}

test('classifySessionError só trata 401 como não autenticado; 500/rede viram erro de sessão', () => {
  const { auth, api } = loadAuthModule();
  assert.equal(typeof auth.classifySessionError, 'function', 'auth.tsx deve exportar classifySessionError');

  const unauth = auth.classifySessionError(new api.ApiError(401, { detail: 'Não autenticado' }));
  assert.equal(unauth.status, 'unauthenticated');
  assert.equal(unauth.user, null);
  assert.equal(unauth.error, null);

  for (const err of [
    new api.ApiError(500, { detail: 'Erro interno' }),
    new api.ApiError(503, { detail: 'Indisponível' }),
    new api.ApiError(0, { code: 'network', detail: 'Sem conexão com o servidor.' }),
    new Error('Failed to fetch'),
  ]) {
    const res = auth.classifySessionError(err);
    assert.equal(res.status, 'error');
    assert.equal(res.user, null);
    assert.ok(res.error instanceof api.ApiError);
  }
});

test('classifySessionResponse diferencia autenticado, visitante e resposta parcial', () => {
  const { auth, api } = loadAuthModule();
  assert.equal(typeof auth.classifySessionResponse, 'function', 'auth.tsx deve exportar classifySessionResponse');

  const user = { id: 'u1', username: 'jogador', roles: ['client'] };
  const ok = auth.classifySessionResponse({ authenticated: true, user });
  assert.equal(ok.status, 'authenticated');
  assert.equal(ok.user, user);
  assert.equal(ok.error, null);

  const anon = auth.classifySessionResponse({ authenticated: false });
  assert.equal(anon.status, 'unauthenticated');
  assert.equal(anon.user, null);
  assert.equal(anon.error, null);

  const partial = auth.classifySessionResponse({ authenticated: true });
  assert.equal(partial.status, 'error');
  assert.equal(partial.user, null);
  assert.ok(partial.error instanceof api.ApiError);
});

test('página do jogo não busca o detalhe nem renderiza quando a sessão é desconhecida', () => {
  // O comportamento em tela é coberto por e2e/card594-sessao-detalhe-jogo.spec.ts.
  const page = readSrc('app/jogos/[slug]/page.tsx');
  assert.match(page, /const sessionUnknown = !me && sessionStatus === 'error';/);
  assert.match(page, /authLoading \|\| sessionUnknown \? null/);
  assert.match(page, /if \(sessionUnknown\) return/);
});
