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

const EMPTY_GAME = {
  slug: '', title: '', short_description: '', description: '', cover_url: '', banner_url: '', trailer_url: '',
  trailer_licensed: false, age_rating: '', release_date: '', requirements: '',
  min_minutes: 10, max_minutes: 120, featured_manual: false, featured_rank: null,
  image_rights_notes: '', stream_rights_allowed: false, is_coming_soon: false,
  platform_codes: ['PS5'], genres: '',
};

test('generos pt-br: InstalledGames exibe aviso descriptionTranslationNotice no fluxo de sugestão do proprietário', () => {
  const installedGamesSrc = fs.readFileSync(
    path.join(__dirname, '../src/components/owner/InstalledGames.tsx'),
    'utf8',
  );
  assert.match(installedGamesSrc, /descriptionTranslationNotice/);
  assert.match(installedGamesSrc, /<Alert inline kind="warn">\{[^}]*notice[^}]*\}<\/Alert>/);
});

test('generos pt-br: applyIgdbMetadata aplica gêneros traduzidos sem sobrescrever edição manual do usuário', () => {
  const mod = loadTs('lib/gameMetadataAutofill.ts');

  const meta = {
    found: true,
    source: 'igdb',
    external_id: '555',
    title: 'God of War',
    slug: 'god-of-war',
    short_description: 'Action adventure in Norse mythology.',
    description: 'Kratos and Atreus embark on a journey.',
    genres: ['Ação', 'Aventura', 'Hack and Slash / Beat em up'],
    platform_codes: ['PS5', 'PS4'],
    age_rating: '18',
    description_language: 'en',
    description_translated: false,
    description_translation_failed: true,
    description_notice: mod.DESCRIPTION_FALLBACK_NOTICE,
  };

  // Sem edição manual: aplica os gêneros em pt-BR
  const auto = mod.applyIgdbMetadata(EMPTY_GAME, meta, new Set(), new Set(), EMPTY_GAME);
  assert.equal(auto.nextForm.genres, 'Ação, Aventura, Hack and Slash / Beat em up');
  assert.equal(mod.descriptionTranslationNotice(meta), mod.DESCRIPTION_FALLBACK_NOTICE);

  // Com edição manual em genres: preserva o que o usuário digitou
  const manualForm = { ...auto.nextForm, genres: 'Ação, Mitologia Nórdica' };
  const manualKeys = new Set(['genres']);
  const preserved = mod.applyIgdbMetadata(manualForm, meta, manualKeys, auto.nextAutofilledKeys, EMPTY_GAME);
  assert.equal(preserved.nextForm.genres, 'Ação, Mitologia Nórdica');
  assert.ok(preserved.skippedManualFields.includes('genres'));
});
