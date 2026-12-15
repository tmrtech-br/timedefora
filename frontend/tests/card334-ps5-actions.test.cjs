const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');
const vm = require('node:vm');

function loadTs(relFromFrontend) {
  const source = fs.readFileSync(path.join(__dirname, '..', relFromFrontend), 'utf8');
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      esModuleInterop: true,
    },
  });
  const mod = { exports: {} };
  vm.runInNewContext(outputText, { exports: mod.exports, module: mod });
  return mod.exports;
}

const { getPs5ActionState, executeUnlinkSonyPs5 } = loadTs('src/lib/psnAccountActions.ts');

test('CT01: PS5 sem vínculos habilita somente Vincular Sony', () => {
  for (const status of ['pending', 'disabled', 'expired', 'error']) {
    const state = getPs5ActionState(
      { agent_id: 'ag-1', status, app_link_status: 'incomplete', app_link_cleanup_pending: false },
      { appLinkOn: true, busy: false },
    );
    assert.equal(state.sonyLinked, false);
    assert.equal(state.sonyStatusLabel, 'Não vinculado');
    assert.equal(state.appStatusLabel, 'Não vinculado');
    assert.equal(state.queryStatusLabel, 'Bloqueado');
    assert.equal(state.sonyAction.mode, 'link');
    assert.equal(state.sonyAction.label, 'Vincular Sony');
    assert.equal(state.sonyAction.variant, 'primary');
    assert.equal(state.sonyAction.disabled, false);
    assert.equal(state.testAuth.disabled, true);
    assert.equal(state.appAction.mode, 'link');
    assert.equal(state.appAction.label, 'Vincular PlayStation App');
    assert.equal(state.appAction.disabled, true);
    assert.equal(state.queryPs5.disabled, true);
  }
});

test('CT02: PS5 apenas com Sony vinculada habilita Desvincular Sony, Testar autenticação e Vincular PlayStation App, mantendo Consultar PS5 bloqueado', () => {
  const state = getPs5ActionState(
    { agent_id: 'ag-1', status: 'linked', app_link_status: 'incomplete', app_link_cleanup_pending: false },
    { appLinkOn: true, busy: false },
  );
  assert.equal(state.sonyLinked, true);
  assert.equal(state.appActive, false);
  assert.equal(state.requiresAppRevokeOnSonyUnlink, false);
  assert.equal(state.sonyStatusLabel, 'Vinculado');
  assert.equal(state.appStatusLabel, 'Não vinculado');
  assert.equal(state.queryStatusLabel, 'Bloqueado');
  assert.equal(state.sonyAction.mode, 'unlink');
  assert.equal(state.sonyAction.label, 'Desvincular Sony');
  assert.equal(state.sonyAction.variant, 'danger');
  assert.equal(state.sonyAction.disabled, false);
  assert.equal(state.testAuth.disabled, false);
  assert.equal(state.appAction.mode, 'link');
  assert.equal(state.appAction.label, 'Vincular PlayStation App');
  assert.equal(state.appAction.disabled, false);
  assert.equal(state.queryPs5.disabled, true);
});

test('CT03: PS5 com Sony e PlayStation App vinculados habilita Desvincular PlayStation App e Consultar PS5', () => {
  const state = getPs5ActionState(
    { agent_id: 'ag-1', status: 'linked', app_link_status: 'active', app_link_cleanup_pending: false },
    { appLinkOn: true, busy: false },
  );
  assert.equal(state.sonyLinked, true);
  assert.equal(state.appActive, true);
  assert.equal(state.requiresAppRevokeOnSonyUnlink, true);
  assert.equal(state.sonyStatusLabel, 'Vinculado');
  assert.equal(state.appStatusLabel, 'Vinculado');
  assert.equal(state.queryStatusLabel, 'Disponível');
  assert.equal(state.sonyAction.label, 'Desvincular Sony');
  assert.equal(state.sonyAction.disabled, false);
  assert.equal(state.testAuth.disabled, false);
  assert.equal(state.appAction.mode, 'revoke');
  assert.equal(state.appAction.label, 'Desvincular PlayStation App');
  assert.equal(state.appAction.variant, 'danger');
  assert.equal(state.appAction.disabled, false);
  assert.equal(state.queryPs5.disabled, false);
});

test('CT04: após desvincular apenas PlayStation App (revoked), Sony e autenticação seguem habilitadas e Consultar PS5 bloqueia', () => {
  const state = getPs5ActionState(
    { agent_id: 'ag-1', status: 'linked', app_link_status: 'revoked', app_link_cleanup_pending: false },
    { appLinkOn: true, busy: false },
  );
  assert.equal(state.sonyAction.label, 'Desvincular Sony');
  assert.equal(state.sonyAction.disabled, false);
  assert.equal(state.testAuth.disabled, false);
  assert.equal(state.appAction.label, 'Vincular PlayStation App');
  assert.equal(state.appAction.disabled, false);
  assert.equal(state.queryPs5.disabled, true);
});

test('#333 preservado: limpeza pendente mantém botão repetível e bloqueia Consultar PS5', () => {
  const withSony = getPs5ActionState(
    { agent_id: 'ag-1', status: 'linked', app_link_status: 'revoked', app_link_cleanup_pending: true },
    { appLinkOn: true, busy: false },
  );
  assert.equal(withSony.appCleanupPending, true);
  assert.equal(withSony.appStatusLabel, 'Limpeza pendente');
  assert.equal(withSony.appAction.mode, 'cleanup');
  assert.equal(withSony.appAction.label, 'Concluir limpeza do PlayStation App');
  assert.equal(withSony.appAction.disabled, false);
  assert.equal(withSony.requiresAppRevokeOnSonyUnlink, true);
  assert.equal(withSony.queryPs5.disabled, true);

  const withoutSony = getPs5ActionState(
    { agent_id: 'ag-1', status: 'disabled', app_link_status: 'revoked', app_link_cleanup_pending: true },
    { appLinkOn: true, busy: false },
  );
  assert.equal(withoutSony.appAction.mode, 'cleanup');
  assert.equal(withoutSony.appAction.disabled, false);
  assert.equal(withoutSony.queryPs5.disabled, true);
});

test('feature flag psapp_link_enabled=false oculta PlayStation App e libera Consultar PS5 só com Sony vinculada', () => {
  const unlinked = getPs5ActionState(
    { agent_id: 'ag-1', status: 'pending', app_link_status: 'incomplete' },
    { appLinkOn: false, busy: false },
  );
  assert.equal(unlinked.appLinkVisible, false);
  assert.equal(unlinked.sonyAction.label, 'Vincular Sony');
  assert.equal(unlinked.testAuth.disabled, true);
  assert.equal(unlinked.queryPs5.disabled, true);

  const linked = getPs5ActionState(
    { agent_id: 'ag-1', status: 'linked', app_link_status: 'incomplete' },
    { appLinkOn: false, busy: false },
  );
  assert.equal(linked.appLinkVisible, false);
  assert.equal(linked.requiresAppRevokeOnSonyUnlink, false);
  assert.equal(linked.sonyAction.label, 'Desvincular Sony');
  assert.equal(linked.testAuth.disabled, false);
  assert.equal(linked.queryPs5.disabled, false);

  const flagOffWithActiveApp = getPs5ActionState(
    { agent_id: 'ag-1', status: 'linked', app_link_status: 'active', app_link_cleanup_pending: false },
    { appLinkOn: false, busy: false },
  );
  assert.equal(flagOffWithActiveApp.appLinkVisible, false);
  assert.equal(flagOffWithActiveApp.requiresAppRevokeOnSonyUnlink, true);

  const flagOffWithPendingCleanup = getPs5ActionState(
    { agent_id: 'ag-1', status: 'linked', app_link_status: 'revoked', app_link_cleanup_pending: true },
    { appLinkOn: false, busy: false },
  );
  assert.equal(flagOffWithPendingCleanup.appLinkVisible, false);
  assert.equal(flagOffWithPendingCleanup.requiresAppRevokeOnSonyUnlink, true);
});

test('ressalva 2: App ativo com Sony expirada/pendente/erro mantém Vincular Sony e Desvincular PlayStation App habilitados sem liberar Consultar PS5', () => {
  for (const status of ['expired', 'pending', 'error', 'disabled']) {
    const state = getPs5ActionState(
      { agent_id: 'ag-1', status, app_link_status: 'active', app_link_cleanup_pending: false },
      { appLinkOn: true, busy: false },
    );
    assert.equal(state.sonyLinked, false);
    assert.equal(state.appActive, true);
    assert.equal(state.sonyAction.mode, 'link');
    assert.equal(state.sonyAction.label, 'Vincular Sony');
    assert.equal(state.sonyAction.disabled, false);
    assert.equal(state.testAuth.disabled, true);
    assert.equal(state.appStatusLabel, 'Vinculado');
    assert.equal(state.appAction.mode, 'revoke');
    assert.equal(state.appAction.label, 'Desvincular PlayStation App');
    assert.equal(state.appAction.variant, 'danger');
    assert.equal(state.appAction.disabled, false);
    assert.equal(state.queryPs5.disabled, true);
    assert.equal(state.steps.sony, 'current');
    assert.equal(state.steps.app, 'done');
    assert.equal(state.steps.query, 'locked');
  }
});

test('sem agente, ações que dependem do agente ficam desabilitadas, mas Desvincular Sony continua disponível', () => {
  const unlinkedNoAgent = getPs5ActionState(
    { agent_id: null, status: 'pending', app_link_status: 'incomplete' },
    { appLinkOn: true, busy: false },
  );
  assert.equal(unlinkedNoAgent.sonyAction.disabled, true);

  const linkedNoAgent = getPs5ActionState(
    { agent_id: null, status: 'linked', app_link_status: 'active' },
    { appLinkOn: true, busy: false },
  );
  assert.equal(linkedNoAgent.sonyAction.disabled, false);
  assert.equal(linkedNoAgent.testAuth.disabled, true);
  assert.equal(linkedNoAgent.queryPs5.disabled, true);
});

test('CT05: executeUnlinkSonyPs5 revoga PlayStation App ANTES de enviar PATCH disabled', async () => {
  const calls = [];
  let refreshed = 0;
  const result = await executeUnlinkSonyPs5({
    path: '/admin/psn-accounts/acc-1',
    password: 'Senha-forte-1',
    requiresAppRevoke: true,
    appLinkVersion: 'ps-app-link-security-v1',
    post: async (url, body) => {
      calls.push({ method: 'POST', url, body });
      if (url.endsWith('/app-link/start')) return { authorization: 'T'.repeat(40), expires_at: '2026-12-15T12:00:00Z' };
      return { state: 'revoked', cleanup_pending: false };
    },
    get: async (url, init) => {
      calls.push({ method: 'GET', url, headers: init?.headers });
      return { revision: 7 };
    },
    patch: async (url, body) => {
      calls.push({ method: 'PATCH', url, body });
      return { status: 'disabled' };
    },
    onRefresh: async () => { refreshed += 1; },
    formatAppError: () => 'erro formatado',
  });

  assert.deepEqual(
    calls.map((c) => `${c.method} ${c.url}`),
    [
      'POST /admin/psn-accounts/acc-1/app-link/start',
      'GET /admin/psn-accounts/acc-1/app-link/state?action=revoke',
      'POST /admin/psn-accounts/acc-1/app-link/revoke',
      'PATCH /admin/psn-accounts/acc-1',
    ],
  );
  assert.deepEqual({ ...calls[0].body }, { password: 'Senha-forte-1', action: 'revoke', version: 'ps-app-link-security-v1' });
  assert.equal(calls[1].headers['X-PSApp-Authorization'], 'T'.repeat(40));
  assert.deepEqual({ ...calls[2].body }, { authorization: 'T'.repeat(40), revision: 7 });
  assert.deepEqual({ ...calls[3].body }, { status: 'disabled' });
  assert.equal(refreshed, 1);
  assert.match(result.message, /Conta Sony e PlayStation App desvinculados/);
});

test('CT08: se app-link/revoke falhar, PATCH disabled NÃO é chamado', async () => {
  const calls = [];
  await assert.rejects(
    () => executeUnlinkSonyPs5({
      path: '/admin/psn-accounts/acc-1',
      password: 'errada',
      requiresAppRevoke: true,
      appLinkVersion: 'ps-app-link-security-v1',
      post: async (url) => {
        calls.push(`POST ${url}`);
        throw new Error('wrong_password');
      },
      get: async (url) => {
        calls.push(`GET ${url}`);
        return { revision: 1 };
      },
      patch: async (url) => {
        calls.push(`PATCH ${url}`);
        return {};
      },
      onRefresh: async () => { calls.push('REFRESH'); },
      formatAppError: () => 'Não foi possível autenticar. Verifique a senha.',
    }),
    /Verifique a senha/,
  );
  assert.deepEqual(calls, ['POST /admin/psn-accounts/acc-1/app-link/start']);
});

test('CT08: se PATCH disabled falhar após revoke, recarrega o estado real do backend e propaga erro', async () => {
  let refreshed = 0;
  await assert.rejects(
    () => executeUnlinkSonyPs5({
      path: '/admin/psn-accounts/acc-1',
      password: 'ok',
      requiresAppRevoke: true,
      appLinkVersion: 'ps-app-link-security-v1',
      post: async (url) => (url.endsWith('/start') ? { authorization: 'A'.repeat(40), expires_at: '' } : { state: 'revoked', cleanup_pending: false }),
      get: async () => ({ revision: 2 }),
      patch: async () => { throw new Error('O agente não respondeu.'); },
      onRefresh: async () => { refreshed += 1; },
      formatAppError: (e) => String(e),
    }),
    /agente não respondeu/,
  );
  assert.equal(refreshed, 1);
});

test('CT06: desvincular Sony sem App chama somente PATCH disabled e recarrega', async () => {
  const calls = [];
  let refreshed = 0;
  const result = await executeUnlinkSonyPs5({
    path: '/admin/psn-accounts/acc-1',
    password: '',
    requiresAppRevoke: false,
    appLinkVersion: 'ps-app-link-security-v1',
    post: async (url) => { calls.push(`POST ${url}`); return {}; },
    get: async (url) => { calls.push(`GET ${url}`); return {}; },
    patch: async (url, body) => { calls.push(`PATCH ${url} ${JSON.stringify(body)}`); return {}; },
    onRefresh: async () => { refreshed += 1; },
    formatAppError: () => 'erro',
  });
  assert.deepEqual(calls, ['PATCH /admin/psn-accounts/acc-1 {"status":"disabled"}']);
  assert.equal(refreshed, 1);
  assert.equal(result.message, 'Conta Sony desvinculada.');
});
