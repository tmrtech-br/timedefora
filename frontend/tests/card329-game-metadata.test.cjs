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

test('autofill aplica metadados IGDB, valida URLs/limites e nunca altera duração ou toggles comerciais', () => {
  const mod = loadTs('lib/gameMetadataAutofill.ts');
  const meta = {
    found: true,
    source: 'igdb',
    external_id: '1942',
    title: 'The Witcher 3: Wild Hunt',
    slug: 'the-witcher-3-wild-hunt',
    short_description: 'RPG de ação em mundo aberto.',
    description: 'História completa de Geralt.',
    cover_url: 'https://images.igdb.com/igdb/image/upload/t_cover_big/co1wyy.jpg',
    banner_url: 'https://evil.example.com/banner.jpg',
    trailer_url: 'https://www.youtube.com/watch?v=XHrskkHf958',
    platform_codes: ['PS4', 'PS5'],
    genres: ['RPG', 'Aventura'],
    age_rating: '18',
    release_date: '2022-12-14',
    requirements: '',
    min_minutes: 999,
    max_minutes: 999,
    stream_rights_allowed: true,
    featured_manual: true,
    is_coming_soon: true,
    trailer_licensed: true,
    image_rights_notes: 'Injetado',
  };

  const res = mod.applyIgdbMetadata(EMPTY_GAME, meta, new Set(), new Set(), EMPTY_GAME);
  assert.equal(res.nextForm.slug, 'the-witcher-3-wild-hunt');
  assert.equal(res.nextForm.cover_url, 'https://images.igdb.com/igdb/image/upload/t_cover_big/co1wyy.jpg');
  assert.equal(res.nextForm.banner_url, '');
  assert.equal(res.nextForm.trailer_url, 'https://www.youtube.com/watch?v=XHrskkHf958');
  assert.deepEqual(res.nextForm.platform_codes, ['PS5', 'PS4']);
  assert.equal(res.nextForm.genres, 'RPG, Aventura');
  assert.equal(res.nextForm.age_rating, '18');
  assert.equal(res.nextForm.release_date, '2022-12-14');
  // Campos protegidos nunca preenchidos automaticamente
  assert.equal(res.nextForm.min_minutes, 10);
  assert.equal(res.nextForm.max_minutes, 120);
  assert.equal(res.nextForm.stream_rights_allowed, false);
  assert.equal(res.nextForm.featured_manual, false);
  assert.equal(res.nextForm.is_coming_soon, false);
  assert.equal(res.nextForm.trailer_licensed, false);
  assert.equal(res.nextForm.image_rights_notes, '');
});

test('autofill não sobrescreve campos editados à mão sem consentimento e limpa residuais ao trocar de jogo', () => {
  const mod = loadTs('lib/gameMetadataAutofill.ts');
  const gameA = {
    found: true,
    source: 'igdb',
    external_id: '1',
    slug: 'jogo-a',
    short_description: 'Resumo A',
    description: 'Desc A',
    cover_url: 'https://images.igdb.com/igdb/image/upload/t_cover_big/a.jpg',
    banner_url: 'https://images.igdb.com/igdb/image/upload/t_1080p/ba.jpg',
    trailer_url: 'https://www.youtube.com/watch?v=aaaaaa11111',
    platform_codes: ['PS5'],
    genres: ['Ação'],
    age_rating: '16',
    release_date: '2024-01-10',
    requirements: '',
  };
  const step1 = mod.applyIgdbMetadata(EMPTY_GAME, gameA, new Set(), new Set(), EMPTY_GAME);
  // Admin editou manualmente o slug e a frase de destaque
  const manual = new Set(['slug', 'short_description']);
  const editedForm = { ...step1.nextForm, slug: 'meu-slug-manual', short_description: 'Minha frase manual' };

  // Troca para Jogo B, que não tem trailer nem classificação nem banner
  const gameB = {
    found: true,
    source: 'igdb',
    external_id: '2',
    slug: 'jogo-b',
    short_description: 'Resumo B',
    description: 'Desc B',
    cover_url: 'https://images.igdb.com/igdb/image/upload/t_cover_big/b.jpg',
    banner_url: null,
    trailer_url: null,
    platform_codes: ['PS4'],
    genres: ['Corrida'],
    age_rating: null,
    release_date: null,
    requirements: '',
  };
  const step2 = mod.applyIgdbMetadata(editedForm, gameB, manual, step1.nextAutofilledKeys, EMPTY_GAME);
  // Editados manualmente preservados
  assert.equal(step2.nextForm.slug, 'meu-slug-manual');
  assert.equal(step2.nextForm.short_description, 'Minha frase manual');
  assert.deepEqual(step2.skippedManualFields.sort(), ['short_description', 'slug']);
  // Residuais de Jogo A limpos quando Jogo B não trouxe valor
  assert.equal(step2.nextForm.banner_url, '');
  assert.equal(step2.nextForm.trailer_url, '');
  assert.equal(step2.nextForm.age_rating, '');
  assert.equal(step2.nextForm.release_date, '');
  // Campos novos de Jogo B aplicados
  assert.equal(step2.nextForm.cover_url, 'https://images.igdb.com/igdb/image/upload/t_cover_big/b.jpg');
  assert.deepEqual(step2.nextForm.platform_codes, ['PS4']);
  assert.equal(step2.nextForm.genres, 'Corrida');

  // Com consentimento explícito, sobrescreve também os campos editados à mão
  const step3 = mod.applyIgdbMetadata(step2.nextForm, gameB, manual, step2.nextAutofilledKeys, EMPTY_GAME, { forceOverwriteManual: true });
  assert.equal(step3.nextForm.slug, 'jogo-b');
  assert.equal(step3.nextForm.short_description, 'Resumo B');
});

test('formatMetadataError diferencia 429, credenciais ausentes e falha/timeout mantendo cadastro manual', () => {
  const mod = loadTs('lib/gameMetadataAutofill.ts');
  const rate = mod.formatMetadataError({ status: 429, code: 'rate_limited' });
  assert.equal(rate.kind, 'rate_limited');
  assert.match(rate.message, /manualmente/i);

  const missing = mod.formatMetadataError({ status: 503, code: 'credentials_missing' });
  assert.equal(missing.kind, 'unconfigured');
  assert.match(missing.message, /manualmente/i);

  const timeout = mod.formatMetadataError({ status: 0, code: 'network' });
  assert.equal(timeout.kind, 'unavailable');
  assert.match(timeout.message, /manual/i);
});

test('TitleCombobox mantém compatibilidade e dispara onSelect opcional ao escolher item', () => {
  const React = require('react');
  const { renderToStaticMarkup } = require('react-dom/server');
  const selected = [];
  let states = [true, ['God of War', 'Astro Bot'], false, 1, false, false, -1];
  let idx = 0;
  const TitleCombobox = loadTs('components/TitleCombobox.tsx', {
    react: {
      ...React,
      useId: () => 'title-cb',
      useRef: (v) => ({ current: v }),
      useEffect: () => {},
      useState: (init) => {
        const i = idx++;
        return [i < states.length ? states[i] : (typeof init === 'function' ? init() : init), () => {}];
      },
    },
    'react/jsx-runtime': require('react/jsx-runtime'),
    '@/lib/api': { api: async () => ({ titles: [], total: 0, has_more: false }) },
    './TitleCombobox.module.css': { root: 'root', list: 'list', sep: 'sep', note: 'note', free: 'free' },
  }).default;

  const htmlWithoutOnSelect = renderToStaticMarkup(
    React.createElement(TitleCombobox, { value: 'God', onChange: () => {} }),
  );
  assert.match(htmlWithoutOnSelect, /<mark>God<\/mark> of War/);
  assert.match(htmlWithoutOnSelect, /Astro Bot/);
  assert.match(htmlWithoutOnSelect, /Da PSN Store/);

  idx = 0;
  const tree = TitleCombobox({ value: 'God', onChange: () => {}, onSelect: (s) => selected.push(s) });
  const list = tree.props.children[1];
  const opts = list.props.children[0];
  opts[0].props.children[1].props.onMouseDown({ preventDefault() {} });
  opts[1].props.children[1].props.onMouseDown({ preventDefault() {} });
  assert.deepEqual(selected, [
    { title: 'God of War', isSystem: true },
    { title: 'Astro Bot', isSystem: false },
  ]);
});

test('R5/R7: Games.tsx não faz side-effects no updater de setF e rejeita .. em URLs IGDB', () => {
  const mod = loadTs('lib/gameMetadataAutofill.ts');
  assert.equal(mod.isValidIgdbImageUrl('https://images.igdb.com/igdb/image/upload/t_x/../../evil.jpg'), false);
  assert.equal(mod.isValidIgdbImageUrl('https://images.igdb.com/igdb/image/upload//co1.jpg'), false);
  assert.equal(mod.isValidIgdbImageUrl('https://images.igdb.com/igdb/image/upload/t_cover_big/co1.jpg'), true);

  const gamesSrc = fs.readFileSync(path.join(__dirname, '../src/components/admin/Games.tsx'), 'utf8');
  assert.doesNotMatch(gamesSrc, /setF\s*\(\s*\([^)]*\)\s*=>/);
});
