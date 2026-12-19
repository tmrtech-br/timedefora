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
  assert.deepEqual(mod.visibleConnectionMethods(ALL, 'unconfigured').map((x) => x.method), ['remote_play_native']);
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

test('card 385: wiring — publicar usa PATCH de jogos e recarrega; histórico e menu usam novas classes', () => {
  const ls = read('components/LaunchScripts.tsx');
  assert.match(ls, /patch\(`\/admin\/games\/\$\{game\.game_id\}`, \{ status: 'published' \}\)/);
  assert.match(ls, /await onSaved\(\)/);
  assert.match(read('components/admin/Consoles.tsx'), /className="test-detail-list"/);
  assert.match(read('components/console-edit/console-edit.css'), /\.ce-menu-group \{[^}]*font-size: 10\.5px/);
});
