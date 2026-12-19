const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function loadTs(file) {
  const exports = {};
  const module = { exports };
  const src = fs.readFileSync(path.join(__dirname, '../src', file), 'utf8');
  const out = ts.transpileModule(src, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText;
  vm.runInThisContext(`(function(exports, require, module) {\n${out}\n})`)(exports, () => { throw Error('import'); }, module);
  return module.exports;
}
const read = (f) => fs.readFileSync(path.join(__dirname, '../src', f), 'utf8');
const mod = loadTs('lib/consoleMethods.ts');
const ALL = ['remote_play_native', 'remote_play_direct', 'remote_play_chiaki', 'hdmi_capture', 'native_remote_play', 'simulated', 'unconfigured'].map((method) => ({ method }));

test('card 385: seletor mostra só Remote Play nativo', () => {
  assert.deepEqual(mod.visibleConnectionMethods(ALL, 'unconfigured').map((x) => x.method), ['remote_play_native', 'unconfigured']);
  assert.deepEqual(mod.visibleConnectionMethods(ALL, 'remote_play_native').map((x) => x.method), ['remote_play_native']);
  assert.deepEqual(mod.visibleConnectionMethods(undefined, 'x'), []);
});

test('card 385: console salvo com outro método mantém esse valor visível (dados preservados)', () => {
  assert.deepEqual(mod.visibleConnectionMethods(ALL, 'remote_play_direct').map((x) => x.method), ['remote_play_native', 'remote_play_direct']);
});

test('card 385: Publicar só para jogo detectado, aprovado e não publicado', () => {
  const ok = { title_id: 'CUSA1', detected_at: 'x', detection_approved_at: 'y', game_status: 'draft' };
  assert.equal(mod.canPublishDetectedGame(ok), true);
  assert.equal(mod.canPublishDetectedGame({ ...ok, game_status: 'published' }), false);
  assert.equal(mod.canPublishDetectedGame({ ...ok, detection_approved_at: null }), false);
  assert.equal(mod.canPublishDetectedGame({ ...ok, detected_at: null }), false);
});

test('card 385: permissão de publicar exige admin e não ter override negado', () => {
  assert.equal(mod.canStaffPublishGames({ roles: ['operator'] }), false);
  assert.equal(mod.canStaffPublishGames({ roles: ['admin'] }), true);
  assert.equal(mod.canStaffPublishGames({ roles: ['admin'], permission_overrides: { 'action:PATCH:/admin/games/{gid}': false } }), false);
  assert.equal(mod.canStaffPublishGames(null), false);
});

test('card 385: permissão exige também a chave de menu Jogos', () => {
  assert.equal(mod.canStaffPublishGames({ roles: ['superadmin'], permission_overrides: { 'menu:jogos': false } }), false);
  assert.equal(mod.canStaffPublishGames({ roles: ['admin'], permission_overrides: { 'level:admin': false } }), false);
});

// Comportamento real: renderiza GameOpening (LaunchScripts.tsx) com o módulo consoleMethods verdadeiro.
function renderGame(game, me, calls) {
  const jsx = (type, props) => ({ type, props });
  const fallback = new Proxy({ __esModule: true, default: 'Component' }, { get: (obj, key) => obj[key] ?? key });
  const imports = {
    react: { useState: (v) => [v, () => {}], useRef: (v) => ({ current: v }), useEffect() {} },
    'react/jsx-runtime': { jsx, jsxs: jsx },
    '@/components/admin/common': { useAction: () => ({ busy: false, run: (fn, ok) => { calls.ok = ok; return fn(); } }) },
    '@/lib/auth': { useAuth: () => ({ me }) },
    '@/lib/consoleMethods': mod,
    '@/lib/api': { patch: async (url, body) => { calls.patch = [url, body]; }, put: async () => {}, post: async () => {}, get: async () => ({}), del: async () => {} },
  };
  const context = { exports: {}, require: (name) => imports[name] ?? fallback };
  vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src/components/LaunchScripts.tsx'), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText, context);
  return context.exports.GameOpening({ base: '/admin/consoles/c', game: { game_id: 'g1', title: 'Jogo', steps: [], title_id: 'PPSA01547',
    detected_at: '2026-12-15', detection_approved_at: '2026-12-15', game_status: 'draft', ...game }, agentReady: true, account: null,
    jobLocked: false, onSaved: async () => { calls.saved = true; } });
}
function nodes(tree) {
  if (Array.isArray(tree)) return tree.flatMap(nodes);
  if (!tree || typeof tree !== 'object') return [];
  return [tree, ...nodes(tree.props?.children)];
}
const publishButton = (tree) => nodes(tree).find((n) => n.type === 'button' && n.props.children === 'Publicar');

test('card 385: botão Publicar chama PATCH de jogos com status published e recarrega', async () => {
  const calls = {};
  const btn = publishButton(renderGame({}, { roles: ['admin'], permission_overrides: {} }, calls));
  assert.ok(btn, 'admin vê Publicar');
  btn.props.onClick();
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.equal(JSON.stringify(calls.patch), JSON.stringify(['/admin/games/g1', { status: 'published' }]));
  assert.equal(calls.saved, true);
});

test('card 385: Publicar oculto para operador, sem menu Jogos, jogo já publicado ou detecção não aprovada', () => {
  const admin = { roles: ['admin'], permission_overrides: {} };
  assert.equal(publishButton(renderGame({}, { roles: ['operator'] }, {})), undefined);
  assert.equal(publishButton(renderGame({}, { roles: ['admin'], permission_overrides: { 'menu:jogos': false } }, {})), undefined);
  assert.equal(publishButton(renderGame({ game_status: 'published' }, admin, {})), undefined);
  assert.equal(publishButton(renderGame({ detection_approved_at: null }, admin, {})), undefined);
});
