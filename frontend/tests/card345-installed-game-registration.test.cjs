const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function loadTs(file, imports = {}) {
  const exports = {};
  const module = { exports };
  const customRequire = (name) => {
    if (name in imports) return imports[name];
    throw Error(`Import inesperado: ${name}`);
  };
  const src = fs.readFileSync(path.join(__dirname, '../src', file), 'utf8');
  const transpiled = ts.transpileModule(src, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText;
  const fn = vm.runInThisContext(`(function(exports, require, module) {\n${transpiled}\n})`);
  fn(exports, customRequire, module);
  return module.exports;
}

const autofill = loadTs('lib/gameMetadataAutofill.ts');
const reg = loadTs('lib/installedGameRegistration.ts', {
  './gameMetadataAutofill': autofill,
});

test('card 345: formulário abre vazio quando código não é reconhecido e bloqueia cadastro quase vazio', () => {
  const empty = reg.initialInstalledGameForm('PS5');
  assert.equal(empty.title, '');
  assert.equal(empty.slug, '');
  assert.equal(empty.short_description, '');
  assert.equal(empty.description, '');
  assert.equal(empty.cover_url, '');
  assert.equal(empty.genres, '');
  assert.deepEqual(empty.platform_codes, ['PS5']);

  // Só título e slug (cadastro quase vazio) deve ser bloqueado
  const almostEmpty = reg.validateInstalledGameForm({ ...empty, title: 'Jogo Teste', slug: 'jogo-teste' }, 'PS5');
  assert.equal(almostEmpty.valid, false);
  assert.ok(almostEmpty.errors.short_description);
  assert.ok(almostEmpty.errors.description);
  assert.ok(almostEmpty.errors.cover_url);
  assert.ok(almostEmpty.errors.genres);
  assert.deepEqual(almostEmpty.missingLabels, ['Frase de destaque', 'Descrição', 'Capa', 'Gêneros']);
});

test('card 345: pré-preenche todos os campos resolvidos por código (IGDB e Sony Store) e rejeita host não confiável', () => {
  const empty = reg.initialInstalledGameForm('PS5');
  const sonyMeta = {
    found: true,
    code: 'PPSA04610',
    source: 'sony_store',
    title: 'Elden Ring',
    slug: 'elden-ring',
    short_description: 'RPG de ação em mundo aberto.',
    description: 'Explore as Terras Intermédias em busca do Anel Prístino.',
    cover_url: 'https://image.api.playstation.com/vulcan/ap/rnd/cover.png',
    banner_url: 'https://evil.example.com/spoof.png',
    genres: ['RPG', 'Ação'],
    release_date: '2022-02-25',
    platform_codes: ['PS4'],
  };

  const applied = reg.applyCodeMetadataToForm(empty, sonyMeta, new Set(), new Set(), 'PS5');
  assert.equal(applied.titleApplied, true);
  assert.equal(applied.nextForm.title, 'Elden Ring');
  assert.equal(applied.nextForm.slug, 'elden-ring');
  assert.equal(applied.nextForm.cover_url, 'https://image.api.playstation.com/vulcan/ap/rnd/cover.png');
  assert.equal(applied.nextForm.banner_url, '');
  assert.equal(applied.nextForm.genres, 'RPG, Ação');
  assert.deepEqual(applied.nextForm.platform_codes, ['PS5', 'PS4']);

  const check = reg.validateInstalledGameForm(applied.nextForm, 'PS5');
  assert.equal(check.valid, true);
  assert.deepEqual(check.missingLabels, []);

  const payload = reg.buildAdminRegisterPayload('PPSA04610', applied.nextForm, '', 'PS5');
  assert.equal(payload.code, 'PPSA04610');
  assert.equal(payload.title, 'Elden Ring');
  assert.equal(payload.slug, 'elden-ring');
  assert.deepEqual(payload.genres, ['RPG', 'Ação']);
  assert.deepEqual(payload.platform_codes, ['PS5', 'PS4']);

  const linkedExisting = reg.buildAdminRegisterPayload('PPSA04610', applied.nextForm, 'game-uuid-1', 'PS5');
  assert.deepEqual(linkedExisting, { code: 'PPSA04610', game_id: 'game-uuid-1' });
});

test('card 345: InstalledGames exibe capa, nome e mantém o código visível, delegando cadastro admin para onRegister', () => {
  const jsx = (type, props) => ({ type, props });
  const mod = loadTs('components/owner/InstalledGames.tsx', {
    react: {
      useEffect() {},
      useId: () => 'inv-heading',
      useRef: () => ({ current: null }),
      useState: (v) => [typeof v === 'function' ? v() : v, () => {}],
    },
    'react/jsx-runtime': { jsx, jsxs: jsx, Fragment: 1 },
    'lucide-react': { PackagePlus: () => null, RefreshCw: () => null },
    '@/lib/gameMetadataAutofill': {}, '@/components/admin/Games': {}, '@/components/TitleCombobox': { default: () => null },
    '@/components/ui': { Alert: () => null, Field: () => null, Modal: () => null },
    '@/lib/api': { post: async () => ({}) },
    '@/lib/format': { dateTime: (s) => s },
    '@/components/admin/common': { useAction: () => ({ run: () => {}, busy: false, msg: null }) },'@/components/busy/Busy': { BusyButton: 'button' }, '@/components/busy/useActing': { useActing: () => ({ act: (_key, task) => task() }) },
  });

  let clickedItem = null;
  const item = {
    code: 'PPSA04610',
    reason: 'unknown',
    name: 'Elden Ring',
    cover_url: 'https://image.api.playstation.com/er.jpg',
  };
  const tree = mod.default({
    scope: 'admin',
    accountId: 'acc-1',
    consoleId: 'con-1',
    inventory: { result: 'success', games: [], pending: [item] },
    onRefreshed: () => {},
    onRegister: (picked) => { clickedItem = picked; },
  });

  // Encontra o item da lista "Jogos instalados sem cadastro"
  const pendingBlock = tree.props.children.find((child) => child && child.props && Array.isArray(child.props.children) && child.props.children[0]?.props?.children === 'Jogos instalados sem cadastro');
  assert.ok(pendingBlock, 'Bloco de jogos sem cadastro deve existir');
  const li = pendingBlock.props.children[1].props.children[0];
  const img = li.props.children[0];
  const labelSpan = li.props.children[1];
  const button = li.props.children[2];

  assert.equal(img.type, 'img');
  assert.equal(img.props.src, 'https://image.api.playstation.com/er.jpg');
  // Nome em negrito mantendo o código <code>PPSA04610</code>
  assert.equal(labelSpan.props.children[0].props.children[0].props.children, 'Elden Ring');
  assert.equal(labelSpan.props.children[1].type, 'code');
  assert.equal(labelSpan.props.children[1].props.children, 'PPSA04610');

  button.props.onClick();
  assert.deepEqual(clickedItem, item);
});

test('card 345: Consoles.tsx usa InstalledGameRegisterModal completo e não o modal mínimo para admin', () => {
  const consolesSrc = fs.readFileSync(path.join(__dirname, '../src/components/admin/Consoles.tsx'), 'utf8');
  assert.match(consolesSrc, /import InstalledGameRegisterModal from '\.\/InstalledGameRegisterModal'/);
  assert.match(consolesSrc, /onRegister=\{\(item\) => setRegisteringGame\(item\)\}/);
  const modalSrc = fs.readFileSync(path.join(__dirname, '../src/components/admin/InstalledGameRegisterModal.tsx'), 'utf8');
  assert.match(modalSrc, /GameRegistrationFields/);
  assert.match(modalSrc, /\/admin\/games\/title-metadata\?/);
  assert.match(modalSrc, /validateInstalledGameForm/);
});
