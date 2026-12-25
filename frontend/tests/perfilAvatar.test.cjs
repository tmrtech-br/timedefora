const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const TWO_MIB = 2 * 1024 * 1024;
const AVATAR_TOO_LARGE_MSG = 'A imagem tem mais de 2 MB. Escolha uma imagem menor.';
const AVATAR_INVALID_TYPE_MSG = 'Envie uma imagem PNG, JPEG ou WebP.';
const SERVICE_UNAVAILABLE_MSG = 'Serviço temporariamente indisponível. Tente novamente em instantes.';
const NETWORK_MSG = 'Sem conexão com o servidor. Verifique sua internet.';

const jsx = (type, props, key) => ({ type, props: props ?? {}, key });
const jsxRuntime = { jsx, jsxs: jsx, Fragment: Symbol('Fragment') };

function loadTsModule(relPath, imports = {}, globals = {}) {
  const src = fs.readFileSync(path.join(__dirname, '../src', relPath), 'utf8');
  const context = {
    exports: {},
    Headers,
    AbortSignal,
    FormData,
    Response,
    URL,
    Date,
    Number,
    Set,
    Map,
    Error,
    Promise,
    require: (name) => {
      if (name in imports) return imports[name];
      throw new Error(`Import inesperado: ${name}`);
    },
    ...globals,
  };
  vm.runInNewContext(
    ts.transpileModule(src, {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2022,
        jsx: ts.JsxEmit.ReactJSX,
        esModuleInterop: true,
      },
    }).outputText,
    context,
  );
  return context.exports;
}

function loadApiAndAvatar(fetchImpl) {
  const apiMod = loadTsModule('lib/api.ts', {}, { fetch: fetchImpl });
  const avatarMod = loadTsModule('lib/avatar.ts', { './api': apiMod }, { fetch: fetchImpl });
  return { apiMod, avatarMod };
}

function createPerfilHarness({ fetchImpl, initialAvatarUrl = '/api/media/avatars/anterior.png' }) {
  const { apiMod, avatarMod } = loadApiAndAvatar(fetchImpl);
  let me = {
    id: 'u1',
    full_name: 'Jogador Teste',
    username: 'jogador',
    email: 'jogador@example.com',
    status: 'active',
    avatar_url: initialAvatarUrl,
    email_verified: true,
    roles: ['user'],
    mfa_enabled: false,
    mfa_verified: false,
    has_password: true,
    unread_notifications: 0,
    marketing_opt_in: false,
    created_at: '2026-01-01T00:00:00Z',
  };
  let nextAvatarUrl = '/api/media/avatars/novo.png';
  let refreshCount = 0;
  let stateIdx = 0;
  let refIdx = 0;
  const states = [];
  const refs = [];

  const reactStub = {
    Suspense: ({ children }) => children,
    useEffect: () => {},
    useRef: (init) => {
      const idx = refIdx++;
      if (!(idx in refs)) refs[idx] = { current: init };
      return refs[idx];
    },
    useState: (init) => {
      const idx = stateIdx++;
      if (!(idx in states)) states[idx] = typeof init === 'function' ? init() : init;
      const setState = (next) => {
        states[idx] = typeof next === 'function' ? next(states[idx]) : next;
      };
      return [states[idx], setState];
    },
  };

  const iconStub = new Proxy({}, { get: () => () => null });
  const userAvatarMod = loadTsModule('components/UserAvatar.tsx', {
    react: reactStub,
    'react/jsx-runtime': jsxRuntime,
  });
  const pageMod = loadTsModule('app/perfil/page.tsx', {
    'next/navigation': { useSearchParams: () => new URLSearchParams() },
    react: reactStub,
    'react/jsx-runtime': jsxRuntime,
    'lucide-react': iconStub,
    '@/components/GoogleButton': { default: () => null },
    '@/components/busy/Busy': { BusyButton: ({ busy, busyLabel, children, ...props }) => jsxRuntime.jsx('button', { ...props, 'aria-busy': busy || undefined, children: busy ? busyLabel : children }) },
    '@/components/PasswordForm': { default: () => null },
    '@/components/busy/useActing': { useActing: () => ({ isActing: () => false, act: (key, task) => task() }) },
    '@/components/AccountDeletion': { default: () => null },
    '@/components/RequireAuth': { default: ({ children }) => children },
    '@/components/UserAvatar': userAvatarMod,
    '@/components/admin/common': { useConfirm: () => [async () => false, null] },
    '@/components/ui': {
      Alert: ({ kind, children }) => ({ type: 'Alert', props: { kind, children } }),
      ErrorBox: () => null,
      Field: ({ children }) => children,
      Modal: () => null,
      PageHeader: () => null,
      Skeleton: () => null,
    },
    '@/lib/api': apiMod,
    '@/lib/avatar': avatarMod,
    '@/lib/auth': {
      useAuth: () => ({
        me,
        refresh: async () => {
          refreshCount += 1;
          me = { ...me, avatar_url: nextAvatarUrl };
        },
      }),
    },
    '@/lib/hooks': { useApi: () => ({ data: null, error: null, reload: async () => {} }) },
    '@/lib/format': { dateTime: () => '', moneyWithCents: () => '' },
    './profile.module.css': { default: {} },
  });

  function renderTree(node) {
    if (node == null || typeof node === 'boolean' || typeof node === 'string' || typeof node === 'number') return node;
    if (Array.isArray(node)) return node.map(renderTree);
    if (typeof node === 'object') {
      if (typeof node.type === 'function') {
        const rendered = renderTree(node.type(node.props || {}));
        return rendered && typeof rendered === 'object' && node.key !== undefined
          ? { ...rendered, key: node.key }
          : rendered;
      }
      return {
        ...node,
        props: {
          ...(node.props || {}),
          children: renderTree(node.props?.children),
        },
      };
    }
    return node;
  }

  function findAll(node, pred, acc = []) {
    if (!node || typeof node !== 'object') return acc;
    if (Array.isArray(node)) {
      for (const item of node) findAll(item, pred, acc);
      return acc;
    }
    if (pred(node)) acc.push(node);
    if (node.props?.children !== undefined) findAll(node.props.children, pred, acc);
    return acc;
  }

  function render() {
    stateIdx = 0;
    refIdx = 0;
    const tree = renderTree(pageMod.default());
    const alerts = findAll(tree, (n) => n.type === 'Alert');
    const fileInputs = findAll(tree, (n) => n.type === 'input' && n.props?.type === 'file');
    const avatarButtons = findAll(tree, (n) => n.type === 'button' && n.props?.['aria-label'] === 'Trocar avatar');
    const removeButtons = findAll(tree, (n) => n.type === 'button' && (n.props?.children === 'Remover foto' || n.props?.children === 'Removendo…'));
    const avatarImgs = avatarButtons.length ? findAll(avatarButtons[0], (n) => n.type === 'img') : [];
    const avatarFallbacks = avatarButtons.length ? findAll(avatarButtons[0], (n) => n.type === 'span' && n.props?.['data-avatar-fallback'] === 'true') : [];
    return {
      tree,
      alert: alerts[0] || null,
      fileInput: fileInputs[0] || null,
      avatarButton: avatarButtons[0] || null,
      removeButton: removeButtons[0] || null,
      avatarImg: avatarImgs[0] || null,
      avatarSrc: avatarImgs[0]?.props?.src ?? null,
      avatarFallback: avatarFallbacks[0] || null,
    };
  }

  async function pickFile(file, initialValue = `C:\\fakepath\\${file.name}`) {
    const view = render();
    assert(view.fileInput, 'Input de avatar deve existir');
    const target = { files: [file], value: initialValue };
    view.fileInput.props.onChange({ currentTarget: target });
    // `onChange` dispara `void upload(file)`; aguarda resolução das microtasks assíncronas.
    await new Promise((resolve) => setTimeout(resolve, 10));
    return { target, view: render() };
  }

  return {
    render,
    pickFile,
    setNextAvatarUrl: (url) => { nextAvatarUrl = url; },
    clickRemove: async () => {
      const view = render();
      assert(view.removeButton, 'Botão Remover foto deve existir');
      view.removeButton.props.onClick();
      await new Promise((resolve) => setTimeout(resolve, 10));
      return render();
    },
    getMe: () => me,
    getRefreshCount: () => refreshCount,
  };
}

test('validateAvatarFile aceita exatamente 2 MiB e formatos válidos, e recusa 2 MiB+1 byte e formatos inválidos', () => {
  const { avatarMod } = loadApiAndAvatar(async () => Response.json({}));

  assert.equal(avatarMod.validateAvatarFile({ name: 'ok.png', size: TWO_MIB, type: 'image/png' }), null);
  assert.equal(avatarMod.validateAvatarFile({ name: 'ok.jpg', size: 1024, type: 'image/jpeg' }), null);
  assert.equal(avatarMod.validateAvatarFile({ name: 'ok.webp', size: 2048, type: 'image/webp' }), null);
  assert.equal(avatarMod.validateAvatarFile({ name: 'sem-mime.jpeg', size: 2048, type: '' }), null);

  assert.equal(
    avatarMod.validateAvatarFile({ name: 'grande.png', size: TWO_MIB + 1, type: 'image/png' }),
    AVATAR_TOO_LARGE_MSG,
  );
  assert.equal(
    avatarMod.validateAvatarFile({ name: 'animado.gif', size: 1024, type: 'image/gif' }),
    AVATAR_INVALID_TYPE_MSG,
  );
  assert.equal(
    avatarMod.validateAvatarFile({ name: 'doc.pdf', size: 1024, type: 'application/pdf' }),
    AVATAR_INVALID_TYPE_MSG,
  );
  assert.equal(
    avatarMod.validateAvatarFile({ name: 'vetor.svg', size: 1024, type: 'image/svg+xml' }),
    AVATAR_INVALID_TYPE_MSG,
  );
  assert.equal(
    avatarMod.validateAvatarFile({ name: 'foto.heic', size: 1024, type: '' }),
    AVATAR_INVALID_TYPE_MSG,
  );
});

test('api() converte 413 e resposta FUNCTION_PAYLOAD_TOO_LARGE não JSON do gateway sem expor texto cru nem IDs internos', async () => {
  const gatewayPayloads = [
    {
      name: '413 text/plain da Vercel',
      res: () => new Response('Request Entity Too Large\n\nFUNCTION_PAYLOAD_TOO_LARGE\n\ngru1::6m4k2-1733999999999-abc123', {
        status: 413,
        headers: { 'Content-Type': 'text/plain; charset=utf-8' },
      }),
    },
    {
      name: '413 HTML de gateway',
      res: () => new Response('<html><head><title>413 Request Entity Too Large</title></head><body>413 Request Entity Too Large</body></html>', {
        status: 413,
        headers: { 'Content-Type': 'text/html' },
      }),
    },
    {
      name: '413 corpo vazio',
      res: () => new Response('', { status: 413 }),
    },
    {
      name: '413 JSON sem detail (erro Vercel)',
      res: () => Response.json({ error: { code: 'FUNCTION_PAYLOAD_TOO_LARGE', message: 'Request Entity Too Large' } }, { status: 413 }),
    },
    {
      name: '413 JSON com detail bruto e id interno',
      res: () => Response.json({ detail: 'Request Entity Too Large FUNCTION_PAYLOAD_TOO_LARGE gru1::xyz999' }, { status: 413 }),
    },
  ];

  for (const tc of gatewayPayloads) {
    const { apiMod } = loadApiAndAvatar(async () => tc.res());
    await assert.rejects(
      apiMod.api('/me/avatar', { method: 'POST', body: new FormData() }),
      (err) => {
        assert(err instanceof apiMod.ApiError, tc.name);
        assert.equal(err.status, 413, tc.name);
        assert.equal(err.message, AVATAR_TOO_LARGE_MSG, tc.name);
        assert.doesNotMatch(err.message, /FUNCTION_PAYLOAD_TOO_LARGE|Request Entity Too Large|gru1::|<html>/i, tc.name);
        return true;
      },
    );
  }

  // Outras rotas: 413 JSON legítimo (ex.: play.py) continua preservando o detail seguro; gateway bruto não vaza.
  {
    const { apiMod } = loadApiAndAvatar(async () => Response.json(
      { code: 'payload_too_large', detail: 'Payload excede o limite de 64 KiB.' },
      { status: 413 },
    ));
    await assert.rejects(
      apiMod.api('/play/s1/input', { method: 'POST', json: {} }),
      (err) => err.status === 413 && err.message === 'Payload excede o limite de 64 KiB.',
    );
  }
  {
    const { apiMod } = loadApiAndAvatar(async () => new Response('FUNCTION_INVOCATION_FAILED gru1::abc987', {
      status: 500,
      headers: { 'Content-Type': 'text/plain' },
    }));
    await assert.rejects(
      apiMod.api('/me/avatar', { method: 'POST', body: new FormData() }),
      (err) => err.status === 500 && err.message === SERVICE_UNAVAILABLE_MSG && !/gru1::|FUNCTION_/.test(err.message),
    );
  }
});

test('Perfil: 2 MiB exato envia POST e atualiza; 2 MiB+1 e formato inválido recusam sem request mantendo avatar e limpando input', async () => {
  let requests = 0;
  const harness = createPerfilHarness({
    fetchImpl: async (url, init) => {
      requests += 1;
      assert.equal(url, '/api/me/avatar');
      assert.equal(init.method, 'POST');
      return Response.json({ avatar_url: '/api/media/avatars/novo.png' }, { status: 200 });
    },
  });

  // 1) 2 MiB + 1 byte -> recusado no cliente sem POST, avatar anterior preservado, input limpo
  const oversized = { name: 'grande.png', size: TWO_MIB + 1, type: 'image/png' };
  const rBig = await harness.pickFile(oversized);
  assert.equal(requests, 0);
  assert.equal(rBig.target.value, '');
  assert.equal(rBig.view.alert?.props?.kind, 'error');
  assert.equal(rBig.view.alert?.props?.children, AVATAR_TOO_LARGE_MSG);
  assert.equal(rBig.view.avatarSrc, '/api/media/avatars/anterior.png');
  assert.equal(harness.getRefreshCount(), 0);
  const firstKey = rBig.view.alert?.key;

  // 2) Seleção repetida do mesmo arquivo funciona e gera novo Alert (key diferente)
  const rRepeat = await harness.pickFile(oversized);
  assert.equal(requests, 0);
  assert.equal(rRepeat.target.value, '');
  assert.equal(rRepeat.view.alert?.props?.children, AVATAR_TOO_LARGE_MSG);
  assert.notEqual(rRepeat.view.alert?.key, firstKey);

  // 3) Formato inválido -> recusado sem POST, avatar anterior preservado
  const invalid = { name: 'animado.gif', size: 1024, type: 'image/gif' };
  const rBadType = await harness.pickFile(invalid);
  assert.equal(requests, 0);
  assert.equal(rBadType.target.value, '');
  assert.equal(rBadType.view.alert?.props?.kind, 'error');
  assert.equal(rBadType.view.alert?.props?.children, AVATAR_INVALID_TYPE_MSG);
  assert.equal(rBadType.view.avatarSrc, '/api/media/avatars/anterior.png');

  // 4) Exatamente 2 MiB válido -> envia POST, atualiza avatar e exibe sucesso
  const exact2MiB = { name: 'exato.png', size: TWO_MIB, type: 'image/png' };
  const rOk = await harness.pickFile(exact2MiB);
  assert.equal(requests, 1);
  assert.equal(rOk.target.value, '');
  assert.equal(rOk.view.alert?.props?.kind, 'ok');
  assert.equal(rOk.view.alert?.props?.children, 'Avatar atualizado.');
  assert.equal(harness.getRefreshCount(), 1);
  assert.equal(rOk.view.avatarSrc, '/api/media/avatars/novo.png');
});

test('Perfil: 413 simulado, resposta não JSON do gateway e falha de rede preservam avatar anterior e permitem nova tentativa', async () => {
  let mode = '413_raw';
  let requests = 0;
  const harness = createPerfilHarness({
    fetchImpl: async () => {
      requests += 1;
      if (mode === '413_raw') {
        return new Response('Request Entity Too Large\n\nFUNCTION_PAYLOAD_TOO_LARGE\n\ngru1::abc123', {
          status: 413,
          headers: { 'Content-Type': 'text/plain' },
        });
      }
      if (mode === '413_json') {
        return Response.json({ detail: 'Imagem muito grande.' }, { status: 413 });
      }
      if (mode === 'non_json_502') {
        return new Response('<!DOCTYPE html><html><body>502 Bad Gateway</body></html>', {
          status: 502,
          headers: { 'Content-Type': 'text/html' },
        });
      }
      if (mode === 'network') {
        throw new TypeError('Failed to fetch');
      }
      return Response.json({ avatar_url: '/api/media/avatars/novo.png' }, { status: 200 });
    },
  });

  const validFile = { name: 'foto.jpg', size: 100_000, type: 'image/jpeg' };

  // 413 não JSON do gateway
  const r1 = await harness.pickFile(validFile);
  assert.equal(r1.view.alert?.props?.kind, 'error');
  assert.equal(r1.view.alert?.props?.children, AVATAR_TOO_LARGE_MSG);
  assert.equal(r1.view.avatarSrc, '/api/media/avatars/anterior.png');
  assert.equal(r1.view.avatarButton?.props?.disabled, false);

  // 413 JSON simulado
  mode = '413_json';
  const r2 = await harness.pickFile(validFile);
  assert.equal(r2.view.alert?.props?.kind, 'error');
  assert.equal(r2.view.alert?.props?.children, AVATAR_TOO_LARGE_MSG);
  assert.equal(r2.view.avatarSrc, '/api/media/avatars/anterior.png');

  // Resposta não JSON (502 HTML)
  mode = 'non_json_502';
  const r3 = await harness.pickFile(validFile);
  assert.equal(r3.view.alert?.props?.kind, 'error');
  assert.equal(r3.view.alert?.props?.children, SERVICE_UNAVAILABLE_MSG);
  assert.equal(r3.view.avatarSrc, '/api/media/avatars/anterior.png');

  // Falha de rede
  mode = 'network';
  const r4 = await harness.pickFile(validFile);
  assert.equal(r4.view.alert?.props?.kind, 'error');
  assert.equal(r4.view.alert?.props?.children, NETWORK_MSG);
  assert.equal(r4.view.avatarSrc, '/api/media/avatars/anterior.png');
  assert.equal(harness.getRefreshCount(), 0);

  // Nova tentativa bem-sucedida depois das falhas
  mode = 'ok';
  const r5 = await harness.pickFile(validFile);
  assert.equal(requests, 5);
  assert.equal(r5.view.alert?.props?.kind, 'ok');
  assert.equal(r5.view.alert?.props?.children, 'Avatar atualizado.');
  assert.equal(r5.view.avatarSrc, '/api/media/avatars/novo.png');
  assert.equal(harness.getRefreshCount(), 1);
});

test('UserAvatar valida URLs seguras, exibe fallback acessível em 404/indisponibilidade sem retries e recupera em novo upload', async () => {
  let stateIdx = 0;
  let refIdx = 0;
  const states = [];
  const refs = [];
  const effects = [];

  const reactStub = {
    useEffect: (fn) => { effects.push(fn); },
    useRef: (init) => {
      const idx = refIdx++;
      if (!(idx in refs)) refs[idx] = { current: init };
      return refs[idx];
    },
    useState: (init) => {
      const idx = stateIdx++;
      if (!(idx in states)) states[idx] = typeof init === 'function' ? init() : init;
      const setState = (next) => {
        states[idx] = typeof next === 'function' ? next(states[idx]) : next;
      };
      return [states[idx], setState];
    },
  };

  const avatarComp = loadTsModule('components/UserAvatar.tsx', {
    react: reactStub,
    'react/jsx-runtime': jsxRuntime,
  });

  // Validação de URL segura (CT04 / CT06)
  assert.equal(avatarComp.resolveSafeAvatarUrl('/api/media/avatars/ok.png'), '/api/media/avatars/ok.png');
  assert.equal(avatarComp.resolveSafeAvatarUrl('https://cdn.example.com/a.webp'), 'https://cdn.example.com/a.webp');
  assert.equal(avatarComp.resolveSafeAvatarUrl(null), null);
  assert.equal(avatarComp.resolveSafeAvatarUrl('   '), null);
  assert.equal(avatarComp.resolveSafeAvatarUrl('//evil.example/a.png'), null);
  assert.equal(avatarComp.resolveSafeAvatarUrl('/api\\evil.png'), null);
  assert.equal(avatarComp.resolveSafeAvatarUrl('javascript:alert(1)'), null);
  assert.equal(avatarComp.resolveSafeAvatarUrl('data:image/svg+xml,<svg/>'), null);
  assert.equal(avatarComp.resolveSafeAvatarUrl('http://insecure.example/a.png'), null);

  // Inicial com fallback seguro (username, fullName, '?')
  assert.equal(avatarComp.avatarInitial('jogador', 'Nome'), 'J');
  assert.equal(avatarComp.avatarInitial('', 'Maria'), 'M');
  assert.equal(avatarComp.avatarInitial('  ', '  '), '?');

  const renderAvatar = (props) => {
    stateIdx = 0;
    refIdx = 0;
    effects.length = 0;
    return avatarComp.default(props);
  };

  // 1) URL válida renderiza <img> com className="avatar" (compatível com desktop e mobile <=360px)
  const v1 = renderAvatar({ src: '/api/media/avatars/broken-404.png', username: 'thiago', className: 'avatar' });
  assert.equal(v1.type, 'img');
  assert.equal(v1.props.src, '/api/media/avatars/broken-404.png');
  assert.equal(v1.props.className, 'avatar');
  assert.equal(v1.props.alt, '');

  // 2) Erro de carregamento (404 / 503 / Storage indisponível) ativa fallback acessível e desmonta <img> (sem retry loop)
  v1.props.onError();
  const v2 = renderAvatar({ src: '/api/media/avatars/broken-404.png', username: 'thiago', className: 'avatar' });
  assert.equal(v2.type, 'span');
  assert.equal(v2.props.className, 'avatar');
  assert.equal(v2.props['aria-hidden'], 'true');
  assert.equal(v2.props['data-avatar-fallback'], 'true');
  assert.equal(v2.props.children, 'T');

  // 3) Re-renderizações com a mesma URL quebrada continuam no fallback (zero novas tentativas)
  const v3 = renderAvatar({ src: '/api/media/avatars/broken-404.png', username: 'thiago', className: 'avatar' });
  assert.equal(v3.type, 'span');
  assert.equal(v3.props.children, 'T');

  // 4) Nova foto enviada (nova URL) volta a renderizar <img> automaticamente
  const v4 = renderAvatar({ src: '/api/media/avatars/nova-foto.png', username: 'thiago', className: 'avatar' });
  assert.equal(v4.type, 'img');
  assert.equal(v4.props.src, '/api/media/avatars/nova-foto.png');

  // 5) Falha ocorrida antes da hidratação (complete && naturalWidth === 0) é detectada via useEffect
  refs[0].current = { complete: true, naturalWidth: 0 };
  for (const fx of effects) fx();
  const v5 = renderAvatar({ src: '/api/media/avatars/nova-foto.png', username: 'thiago', className: 'avatar' });
  assert.equal(v5.type, 'span');
  assert.equal(v5.props.children, 'T');
});

test('Perfil: 503 avatar_storage_unavailable preserva avatar anterior e erro na <img> exibe fallback até novo upload', async () => {
  let failUpload = true;
  const harness = createPerfilHarness({
    initialAvatarUrl: '/api/media/avatars/quebrado-404.png',
    fetchImpl: async () => {
      if (failUpload) {
        return Response.json(
          { code: 'avatar_storage_unavailable', detail: 'Não foi possível salvar a foto de perfil no momento. Tente novamente em instantes.' },
          { status: 503 },
        );
      }
      return Response.json({ avatar_url: '/api/media/avatars/novo.png' }, { status: 200 });
    },
  });

  // Inicialmente tenta renderizar a foto quebrada; onError ativa o fallback acessível no botão Trocar avatar
  const initial = harness.render();
  assert.equal(initial.avatarSrc, '/api/media/avatars/quebrado-404.png');
  initial.avatarImg.props.onError();
  const afterErr = harness.render();
  assert.equal(afterErr.avatarSrc, null);
  assert.equal(afterErr.avatarFallback?.props?.children, 'J');
  assert.equal(afterErr.avatarFallback?.props?.['aria-hidden'], 'true');

  // Simula indisponibilidade de Storage no upload (503): mostra mensagem amigável sem quebrar a tela
  const validFile = { name: 'foto.png', size: 12_000, type: 'image/png' };
  const r503 = await harness.pickFile(validFile);
  assert.equal(r503.view.alert?.props?.kind, 'error');
  assert.equal(r503.view.alert?.props?.children, 'Não foi possível salvar a foto de perfil no momento. Tente novamente em instantes.');
  assert.equal(r503.view.avatarButton?.props?.disabled, false);

  // Novo upload bem-sucedido restaura a imagem imediatamente
  failUpload = false;
  const rOk = await harness.pickFile(validFile);
  assert.equal(rOk.view.alert?.props?.kind, 'ok');
  assert.equal(rOk.view.avatarSrc, '/api/media/avatars/novo.png');
  assert.equal(rOk.view.avatarFallback, null);
});

test('Perfil: Remover foto envia DELETE /me/avatar, atualiza fallback e trata erro preservando avatar', async () => {
  let shouldFail = true;
  const calls = [];
  const harness = createPerfilHarness({
    initialAvatarUrl: '/api/media/avatars/google-importado.jpg',
    fetchImpl: async (url, init) => {
      calls.push({ url, method: init?.method });
      if (shouldFail) {
        return Response.json({ detail: 'Falha temporária.' }, { status: 503 });
      }
      return Response.json({ avatar_url: null }, { status: 200 });
    },
  });

  const initial = harness.render();
  assert(initial.removeButton, 'Botão Remover foto deve aparecer quando há avatar');
  assert.equal(initial.avatarSrc, '/api/media/avatars/google-importado.jpg');

  // Falha preserva avatar e exibe erro
  const afterFail = await harness.clickRemove();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, '/api/me/avatar');
  assert.equal(calls[0].method, 'DELETE');
  assert.equal(afterFail.alert?.props?.kind, 'error');
  assert.equal(afterFail.avatarSrc, '/api/media/avatars/google-importado.jpg');
  assert.equal(harness.getRefreshCount(), 0);

  // Sucesso remove foto, esconde botão e mostra inicial de fallback
  shouldFail = false;
  harness.setNextAvatarUrl(null);
  const afterOk = await harness.clickRemove();
  assert.equal(calls.length, 2);
  assert.equal(afterOk.alert?.props?.kind, 'ok');
  assert.equal(afterOk.alert?.props?.children, 'Foto de perfil removida.');
  assert.equal(afterOk.avatarSrc, null);
  assert.equal(afterOk.avatarFallback?.props?.children, 'J');
  assert.equal(afterOk.removeButton, null);
  assert.equal(harness.getRefreshCount(), 1);
});
