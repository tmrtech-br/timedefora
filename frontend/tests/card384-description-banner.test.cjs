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

test('card 384: descriptionTranslationNotice exibe aviso apenas no fallback em inglês e mantém campos editáveis', () => {
  const mod = loadTs('lib/gameMetadataAutofill.ts');

  assert.equal(mod.descriptionTranslationNotice({ found: true, description_translation_failed: false }), null);

  const fallbackMeta = {
    found: true,
    source: 'igdb',
    external_id: '10',
    title: 'Astro Bot',
    short_description: 'Join Astro on a space adventure.',
    description: 'Join Astro on a space adventure across 50 planets.',
    description_language: 'en',
    description_translated: false,
    description_translation_failed: true,
    description_notice: 'Não foi possível traduzir a descrição automaticamente. O texto original em inglês foi mantido e pode ser editado abaixo.',
  };

  const notice = mod.descriptionTranslationNotice(fallbackMeta);
  assert.ok(notice);
  assert.match(notice, /inglês/i);

  const applied = mod.applyIgdbMetadata(EMPTY_GAME, fallbackMeta, new Set(), new Set(), EMPTY_GAME);
  assert.equal(applied.nextForm.short_description, fallbackMeta.short_description);
  assert.equal(applied.nextForm.description, fallbackMeta.description);
});

test('card 384: os 3 fluxos (admin consoles, admin jogos, proprietário) usam descriptionTranslationNotice e endpoint de metadados', () => {
  const installedModal = fs.readFileSync(path.join(__dirname, '../src/components/admin/InstalledGameRegisterModal.tsx'), 'utf8');
  const adminGames = fs.readFileSync(path.join(__dirname, '../src/components/admin/Games.tsx'), 'utf8');
  const ownerGames = fs.readFileSync(path.join(__dirname, '../src/components/owner/OwnerGames.tsx'), 'utf8');

  for (const src of [installedModal, adminGames, ownerGames]) {
    assert.match(src, /descriptionTranslationNotice\(/);
    assert.match(src, /<Alert inline kind="warn">\{translationNotice\}<\/Alert>/);
  }
  assert.match(ownerGames, /\/owner\/games\/title-metadata/);
  assert.match(ownerGames, /onTitleSelect=/);
});

test('card 384: HeroCarousel preenche o quadro com fundo derivado do banner e mantém o banner inteiro sem distorcer', () => {
  const heroTsx = fs.readFileSync(path.join(__dirname, '../src/components/HeroCarousel.tsx'), 'utf8');
  const designCss = fs.readFileSync(path.join(__dirname, '../src/app/design.css'), 'utf8');

  assert.match(heroTsx, /className="hero-art-bg"/);
  assert.match(heroTsx, /className="hero-art-img"/);
  assert.match(heroTsx, /hero-art--custom/);
  assert.match(heroTsx, /onError=/);

  // Fundo: mesma imagem, cover + desfoque, preenche o quadro todo
  const bgRule = designCss.match(/\.hero-art-bg\s*\{[^}]*\}/);
  assert.ok(bgRule, 'Regra .hero-art-bg ausente em design.css');
  assert.match(bgRule[0], /object-fit:\s*cover/);
  assert.match(bgRule[0], /blur\(/);

  // Primeiro plano: banner inteiro (contain), altura do quadro, encostado à direita
  const imgRule = designCss.match(/\.hero-art-img\s*\{[^}]*\}/);
  assert.ok(imgRule, 'Regra .hero-art-img ausente em design.css');
  assert.match(imgRule[0], /object-fit:\s*contain/);
  assert.match(imgRule[0], /height:\s*100%/);
  assert.match(imgRule[0], /width:\s*auto/);

  const customRule = designCss.match(/\.hero-art--custom\s*\{[^}]*\}/);
  assert.ok(customRule, 'Regra .hero-art--custom ausente em design.css');
  assert.match(customRule[0], /background-image:\s*none/);
  assert.match(customRule[0], /overflow:\s*hidden/);
});
