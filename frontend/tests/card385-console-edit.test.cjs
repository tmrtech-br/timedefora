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
const cacheMod = loadTs('lib/gameStatusCache.ts');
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
  cacheMod.clearGameStatusCache();
  const jsx = (type, props) => ({ type, props });
  const fallback = new Proxy({ __esModule: true, default: 'Component' }, { get: (obj, key) => obj[key] ?? key });
  const imports = {
    react: { useState: (v) => [typeof v === 'function' ? v() : v, () => {}], useRef: (v) => ({ current: v }), useEffect() {} },
    'react/jsx-runtime': { jsx, jsxs: jsx },
    '@/components/admin/common': { useAction: () => ({ busy: false, run: (fn, ok) => { calls.ok = ok; return fn(); } }) },
    '@/lib/auth': { useAuth: () => ({ me }) },
    '@/components/busy/Busy': { BusyButton: 'button' },
    '@/lib/consoleMethods': mod,
    '@/lib/gameStatusCache': cacheMod,
    '@/components/Toaster': { toast: (kind, text) => { (calls.toasts ||= []).push([kind, text]); } },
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

const publishLabel = (tree) => { const b = publishButton(tree); return b && b.props; };
const findBtn = (tree, label) => nodes(tree).find((n) => n.type === 'button' && n.props.children === label || (n.type === 'button' && Array.isArray(n.props.children) && n.props.children.includes(label)));

test('card 385: Publicar oculto para operador, sem menu Jogos ou detecção não aprovada', () => {
  const admin = { roles: ['admin'], permission_overrides: {} };
  assert.equal(publishButton(renderGame({}, { roles: ['operator'] }, {})), undefined);
  assert.equal(publishButton(renderGame({}, { roles: ['admin'], permission_overrides: { 'menu:jogos': false } }, {})), undefined);
  assert.equal(publishButton(renderGame({ detection_approved_at: null }, admin, {})), undefined);
});

test('card 385: jogo já publicado mostra só "Publicar" desabilitado e não chama PATCH', () => {
  const calls = {};
  const tree = renderGame({ game_status: 'published' }, { roles: ['admin'], permission_overrides: {} }, calls);
  assert.equal(publishButton(tree).props.disabled, true);
  const btn = nodes(tree).find((n) => n.type === 'button' && String(n.props.title).includes('já está publicado'));
  assert.ok(btn, 'botão visível');
  assert.equal(btn.props.disabled, true);
  assert.match(JSON.stringify(btn.props.children), /Publicar/);
  assert.doesNotMatch(JSON.stringify(btn.props.children), /Já publicado/);
});

test('card 385: avisos de jogo detectado e não publicado', () => {
  assert.equal(mod.unpublishedGameNotice([], true), null);
  assert.match(mod.unpublishedGameNotice(['Astro Bot'], true), /Astro Bot.*não foi publicado.*botão Publicar/);
  assert.match(mod.unpublishedGameNotice(['A', 'B'], false), /A, B.*administrador/);
  const awaiting = mod.unpublishedGameNotice(['A'], true, true);
  assert.match(awaiting, /Aprove o reconhecimento/);
  assert.doesNotMatch(awaiting, /botão Publicar/);
  assert.match(mod.unpublishedGameNotice(['A'], false, true), /administrador/);
  assert.equal(mod.unpublishedAwaitingApproval([{ title: 'A', title_id: 'X', detected_at: 'd', game_status: 'draft', detection_approved_at: null }]), true);
  assert.equal(mod.unpublishedAwaitingApproval([{ title: 'A', title_id: 'X', detected_at: 'd', game_status: 'draft', detection_approved_at: 'y' }]), false);
  assert.equal(mod.unpublishedToastKey('c1'), 'unpublished:c1');
  const games = [
    { title: 'A', title_id: 'X', detected_at: 'd', game_status: 'draft' },
    { title: 'B', title_id: 'X', detected_at: 'd', game_status: 'published' },
    { title: 'C', title_id: null, detected_at: null, game_status: 'draft' },
  ];
  assert.deepEqual(Array.from(mod.unpublishedDetectedTitles(games)), ['A']);
});

// Forma real do payload de GET /admin/consoles/{id}/launch-scripts (colunas do SELECT de launch_scripts._list, com nulls).
const REAL_ROW = { game_id: 'g1', title: 'Grand Theft Auto VI', slug: 'gta-vi', game_status: 'published', steps: [], images: {}, updated_at: null,
  title_id: 'PPSA09999', title_name: 'Grand Theft Auto VI', settle_seconds: null, evidence_png: null, detected_at: '2026-12-01T12:00:00+00:00',
  detection_submitted_at: null, detection_approved_at: '2026-12-01T12:05:00+00:00', detection_notes: null };
const ADMIN = { roles: ['superadmin'], permission_overrides: {} };
const publishLike = (tree) => nodes(tree).find((n) => n.type === 'button' && /publicad|Publicar/.test(JSON.stringify(n.props.children)) && String(n.props.title).match(/publica|Verificando/i));

test('card 385: payload real com game_status published => botão "Publicar" desabilitado', () => {
  const btn = publishLike(renderGame(REAL_ROW, ADMIN, {}));
  assert.ok(btn);
  assert.equal(btn.props.disabled, true);
  assert.match(JSON.stringify(btn.props.children), /Publicar/);
  assert.doesNotMatch(JSON.stringify(btn.props.children), /Já publicado/);
});

test('card 385: API antiga sem game_status => botão desabilitado (estado desconhecido), nunca habilitado', () => {
  const { game_status, ...old } = REAL_ROW;
  const btn = publishLike(renderGame({ ...old, game_status: undefined }, ADMIN, {}));
  assert.ok(btn);
  assert.equal(btn.props.disabled, true);
  assert.match(String(btn.props.title), /Verificando/);
});

test('card 385: rascunho com payload real => botão Publicar habilitado', () => {
  const btn = publishLike(renderGame({ ...REAL_ROW, game_status: 'draft' }, ADMIN, {}));
  assert.equal(btn.props.disabled, false);
});

test('card 385: API sem game_status = desconhecido, sem aviso falso de não publicado', () => {
  const unknown = { title: 'A', title_id: 'X', detected_at: 'd', detection_approved_at: 'y' };
  assert.deepEqual(Array.from(mod.unpublishedDetectedTitles([unknown, { ...unknown, game_status: null }])), []);
  assert.equal(mod.unpublishedAwaitingApproval([{ ...unknown, detection_approved_at: null }]), false);
  assert.deepEqual(Array.from(mod.unpublishedDetectedTitles([{ ...unknown, game_status: 'draft' }])), ['A']);
});

test('card 385: cache de estado do jogo — 1 GET por jogo, dedupe de chamadas simultâneas, limite e TTL', async () => {
  cacheMod.clearGameStatusCache();
  let gets = 0;
  const fetcher = async () => { gets += 1; return { status: 'published' }; };
  const [a, b] = await Promise.all([cacheMod.loadGameStatus('g1', fetcher), cacheMod.loadGameStatus('g1', fetcher)]);
  assert.equal(a, 'published'); assert.equal(b, 'published'); assert.equal(gets, 1);
  assert.equal(await cacheMod.loadGameStatus('g1', fetcher), 'published'); assert.equal(gets, 1);
  assert.equal(cacheMod.cachedGameStatus('g1', Date.now() + 61_000), undefined);
  for (let i = 0; i < 150; i++) cacheMod.rememberGameStatus(`x${i}`, 'draft');
  assert.equal(cacheMod.cachedGameStatus('x0'), undefined);
  assert.equal(cacheMod.cachedGameStatus('x149'), 'draft');
  assert.equal(await cacheMod.loadGameStatus('boom', async () => { throw new Error('x'); }), undefined);
});
