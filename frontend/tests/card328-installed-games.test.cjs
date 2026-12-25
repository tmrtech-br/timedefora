const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function load(file, imports) {
  const context = { exports: {}, require: (name) => {
    if (name in imports) return imports[name];
    throw Error(`Import inesperado: ${name}`);
  } };
  vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src', file), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText, context);
  return context.exports;
}

const lib = load('components/owner/InstalledGames.tsx', {
  react: { useEffect() {}, useState: (v) => [typeof v === 'function' ? v() : v, () => {}] },
  'react/jsx-runtime': { jsx() {}, jsxs() {}, Fragment: 1 },
  'lucide-react': {}, '@/lib/gameMetadataAutofill': {}, '@/components/admin/Games': {}, '@/components/TitleCombobox': { default: () => null }, '@/components/ui': {}, '@/lib/api': {}, '@/lib/format': {}, '@/components/admin/common': {},'@/components/busy/Busy': { BusyButton: 'button' }, '@/components/busy/useActing': { useActing: () => ({ act: (_key, task) => task() }) },
});

const T0 = Date.parse('2026-12-14T12:00:00Z');
const inv = (extra = {}) => ({ result: 'success', games: [{ id: 'g', title: 'GT7' }], pending: [],
  captured_at: '2026-12-14T12:00:00Z', expires_at: '2026-12-14T12:05:00Z', refresh_after: '2026-12-14T12:00:30Z', ...extra });

test('lista com mais de 5 minutos expira e pede para atualizar', () => {
  assert.equal(lib.inventoryExpired(inv(), T0 + 299_000), false);
  assert.equal(lib.inventoryExpired(inv(), T0 + 300_000), true);
  assert.equal(lib.inventoryNotice(inv(), T0 + 301_000), 'A lista de jogos expirou. Atualize a lista.');
  assert.equal(lib.inventoryNotice(inv(), T0 + 10_000), null);
});

test('falha da Sony não vira lista expirada nem libera jogos', () => {
  const failed = inv({ result: 'unavailable', games: [] });
  assert.equal(lib.inventoryExpired(failed, T0 + 999_000), false);
  assert.match(lib.inventoryNotice(failed, T0), /Sony/);
});

test('instalados sem cadastro se separam dos que aguardam a equipe', () => {
  const split = lib.splitPending(inv({ pending: [{ code: 'PPSA11111', reason: 'unknown' },
    { code: 'PPSA22222', reason: 'ambiguous' }, { code: 'PPSA33333', reason: 'unpublished' }] }));
  assert.deepEqual(split.unregistered.map((p) => p.code), ['PPSA11111']);
  assert.deepEqual(split.waiting.map((p) => p.code), ['PPSA22222', 'PPSA33333']);
});

test('admin e proprietário usam o prefixo e a rota corretos', () => {
  assert.equal(lib.refreshPath('admin', 'a1', 'c1'), '/admin/psn-accounts/a1/games/refresh?console_id=c1');
  assert.equal(lib.refreshPath('owner', 'a1', 'c1'), '/owner/psn-accounts/a1/games/refresh?console_id=c1');
  const form = { title: ' FIFA 27 ', cover_url: '', game_id: '' };
  const admin = lib.registerRequest('admin', 'a1', 'c1', 'PPSA11111', form);
  assert.equal(admin.path, '/admin/psn-accounts/a1/games/register?console_id=c1');
  assert.deepEqual({ ...admin.body }, { code: 'PPSA11111', title: 'FIFA 27', cover_url: null });
  assert.deepEqual({ ...lib.registerRequest('admin', 'a1', 'c1', 'PPSA11111', { ...form, game_id: 'g9' }).body },
    { code: 'PPSA11111', game_id: 'g9' });
  const owner = lib.registerRequest('owner', 'a1', 'c1', 'PPSA11111', form);
  assert.equal(owner.path, '/owner/consoles/c1/game-drafts');
  assert.deepEqual({ ...owner.body }, { title: 'FIFA 27', cover_url: null, installed_code: 'PPSA11111' });
});

test('regressão: falha na leitura da lista não quebra e não libera o catálogo', () => {
  assert.equal(lib.inventoryExpired(undefined), false);
  assert.equal(lib.inventoryExpired(null), false);
  const failed = lib.linkState('a1', undefined, { status: 500 });
  assert.deepEqual({ ...failed, installed: [...failed.installed] }, { restricted: true, failed: true, expired: false, installed: [] });
  assert.equal(lib.linkState('a1', undefined, { status: 404 }).restricted, false);   // recurso desligado: fluxo antigo
  assert.equal(lib.linkState(null, undefined, { status: 500 }).restricted, false);   // PS4/sem conta
  const ok = lib.linkState('a1', inv(), null, T0 + 1000);
  assert.deepEqual([ok.restricted, ok.expired, ok.installed.length], [true, false, 1]);
  assert.equal(lib.linkState('a1', inv(), null, T0 + 301_000).installed.length, 0);
});

test('card 332: nome aparece junto do código, preenche o cadastro e a lista rola acima de 3', () => {
  const src = fs.readFileSync(path.join(__dirname, '../src/components/owner/InstalledGames.tsx'), 'utf8');
  assert.match(src, /p\.name && <><strong>\{p\.name\}<\/strong>/);
  assert.match(src, /title: name \?\? ''/);
  assert.match(src, /const scrollable = unregistered\.length > 3;/);
  const css = fs.readFileSync(path.join(__dirname, '../src/app/globals.css'), 'utf8');
  assert.match(css, /\.installed-pending\.scroll \{ max-height: 220px; overflow-y: auto;/);
  assert.doesNotMatch(css, /\.installed-pending li span \{[^}]*nowrap/);   // celular não corta código nem motivo
});
