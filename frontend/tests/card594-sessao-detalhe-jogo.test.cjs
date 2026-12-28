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

// AuthProvider real, com um React mínimo (hooks por ordem) e temporizador controlado.
function mountProvider() {
  const cells = [];
  let index = 0;
  const cell = (initial) => {
    const i = index++;
    if (!(i in cells)) cells[i] = initial;
    return i;
  };
  const React = {
    createContext: () => ({ Provider: 'Provider' }),
    useState: (initial) => {
      const i = cell(initial);
      return [cells[i], (value) => { cells[i] = value; }];
    },
    useRef: (initial) => cells[cell({ current: initial })],
    useCallback: (fn) => cells[cell(fn)],
    useEffect: () => {},
    useContext: () => null,
  };
  class ApiError extends Error {
    constructor(status, body) { super(body.detail); this.status = status; this.code = body.code; }
  }
  const calls = [];
  const deferred = () => new Promise((resolve, reject) => calls.push({ resolve, reject }));
  const timers = new Map();
  let timerId = 0;
  const exports = {};
  vm.runInNewContext(ts.transpileModule(readSrc('lib/auth.tsx'), {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText, {
    exports,
    AbortController,
    setTimeout: (fn) => { timers.set(++timerId, fn); return timerId; },
    clearTimeout: (id) => { timers.delete(id); },
    require: (name) => {
      if (name === 'react') return React;
      if (name === 'react/jsx-runtime') return { jsx: (_type, props) => props, jsxs: (_type, props) => props };
      if (name === 'next/navigation') return { usePathname: () => '/', useRouter: () => ({ replace: () => {} }) };
      return {
        ApiError,
        // Como o fetch real: abortar rejeita a chamada.
        get: (_path, init) => new Promise((resolve, reject) => {
          calls.push({ resolve, reject });
          init?.signal?.addEventListener('abort', () => reject(new ApiError(0, { detail: 'abortada', code: 'network' })));
        }),
        post: deferred,
      };
    },
  });
  const render = () => { index = 0; return exports.AuthProvider({ children: null }).value; };
  const flush = () => new Promise((resolve) => setImmediate(resolve));
  const expire = () => { for (const fn of [...timers.values()]) fn(); timers.clear(); };
  render();
  return { render, calls, flush, expire, ApiError };
}

const USER = { id: 'u1', username: 'jogador', roles: ['client'] };
const AUTHENTICATED = { authenticated: true, user: USER };

async function login(app) {
  const done = app.render().refresh();
  app.calls.at(-1).resolve(AUTHENTICATED);
  await done;
}

test('sessão lenta (mais de 15 s): continua carregando, sem parecer deslogado, e a resposta tardia vale', async () => {
  const app = mountProvider();
  const done = app.render().refresh();
  app.expire();
  await app.flush();
  let auth = app.render();
  assert.equal(auth.loading, true, 'loading=false com me=null faz RequireAuth mandar para /entrar');
  assert.equal(auth.sessionStatus, 'error');

  app.calls[0].resolve(AUTHENTICATED);
  await done;
  auth = app.render();
  assert.equal(auth.me, USER);
  assert.equal(auth.loading, false);
  assert.equal(auth.sessionStatus, 'authenticated');
});

test('logado: checagem lenta, 500 ou resposta vazia mantêm o usuário; só 401 desloga', async () => {
  const app = mountProvider();
  await login(app);
  for (const finish of [
    (call) => { app.expire(); call.resolve(AUTHENTICATED); },
    (call) => call.reject(new app.ApiError(500, { detail: 'Erro' })),
    (call) => call.resolve({}),
  ]) {
    const done = app.render().refresh();
    finish(app.calls.at(-1));
    await done;
    assert.equal(app.render().me, USER);
    assert.equal(app.render().sessionStatus, 'authenticated');
  }
  const done = app.render().refresh();
  app.calls.at(-1).reject(new app.ApiError(401, { detail: 'Não autenticado' }));
  await done;
  assert.equal(app.render().me, null);
  assert.equal(app.render().sessionStatus, 'unauthenticated');
});

test('checagem iniciada durante o POST de logout não restaura o usuário', async () => {
  const app = mountProvider();
  await login(app);
  const left = app.render().logout();
  const post = app.calls.at(-1);
  const late = app.render().refresh();
  const check = app.calls.at(-1);
  post.resolve({});
  await left;
  check.resolve(AUTHENTICATED);
  await late;
  assert.equal(app.render().me, null);
  assert.equal(app.render().sessionStatus, 'unauthenticated');
});

test('refresh superado só resolve depois que a checagem mais nova aplicou o estado', async () => {
  const app = mountProvider();
  let settled = false;
  const first = app.render().refresh().then(() => { settled = true; });
  const second = app.render().refresh();
  app.calls[0].resolve(AUTHENTICATED);
  await app.flush();
  assert.equal(settled, false);
  app.calls[1].resolve(AUTHENTICATED);
  await Promise.all([first, second]);
  assert.equal(app.render().me, USER);
});

test('erro que não é ApiError mostra mensagem em português', async () => {
  const app = mountProvider();
  const done = app.render().refresh();
  app.calls[0].reject(new Error('This operation was aborted'));
  await done;
  assert.equal(app.render().sessionError.message, 'Não foi possível verificar sua sessão. Tente novamente.');
});
