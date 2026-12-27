const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');

function loadTs(relPath, mocks = {}) {
  const fullPath = path.join(__dirname, '..', 'src', relPath);
  const code = ts.transpileModule(fs.readFileSync(fullPath, 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText;
  const context = {
    exports: {},
    module: { exports: {} },
    require: (name) => (name in mocks ? mocks[name] : require(name)),
    window: { matchMedia: () => ({ matches: true, addEventListener() {}, removeEventListener() {} }) },
    document: { visibilityState: 'visible', addEventListener() {}, removeEventListener() {} },
  };
  context.module.exports = context.exports;
  vm.runInNewContext(code, context);
  return context.module.exports;
}

const iconStub = (name) => (props) => React.createElement('svg', { ...props, 'data-icon': name });
const lucideStub = new Proxy({}, { get: (_, prop) => iconStub(String(prop)) });
const linkStub = ({ href, children, ...rest }) => React.createElement('a', { href, ...rest }, children);

function loadHeroCarousel() {
  const format = loadTs('lib/format.ts');
  return loadTs('components/HeroCarousel.tsx', {
    'next/link': { __esModule: true, default: linkStub },
    'lucide-react': lucideStub,
    '@/lib/api': { get: () => new Promise(() => {}) },
    '@/lib/format': format,
  }).default;
}

const baseSlide = {
  id: 'g-rl',
  slug: 'rocket-league',
  title: 'Rocket League',
  cover_url: null,
  banner_url: '/logo.png',
  short_description: 'Futebol sobre rodas.',
  platforms: [],
  genres: ['Livre'],
  release_date: null,
  is_demo: false,
  status: 'available',
  status_label: 'Disponível',
  queue_size: 0,
  estimated_wait_minutes: null,
  next_start_at: null,
  starting_price_cents: 100,
  price_per_minute_cents: 100,
};

test('Card 563 (UX-02b): HeroCarousel mostra preço por minuto quando não há pacotes cadastrados', () => {
  const HeroCarousel = loadHeroCarousel();
  const html = renderToStaticMarkup(
    React.createElement(HeroCarousel, {
      slides: [{ ...baseSlide, packages: [], price_per_minute_cents: 100 }],
      streams: false,
      demo: false,
    }),
  );
  assert.doesNotMatch(html, /Pacotes ainda não configurados/);
  assert.match(html, /class="price-line"/);
  assert.match(html, /R\$(?:&nbsp;|\s)1,00\/min/);
  assert.match(html, /<hr\/>/);
  assert.match(html, /Livre agora/);
});

test('Card 563 (UX-02b): HeroCarousel omite placeholder e separador quando não há pacotes nem preço por minuto', () => {
  const HeroCarousel = loadHeroCarousel();
  const html = renderToStaticMarkup(
    React.createElement(HeroCarousel, {
      slides: [{ ...baseSlide, packages: [], price_per_minute_cents: null }],
      streams: false,
      demo: false,
    }),
  );
  assert.doesNotMatch(html, /Pacotes ainda não configurados/);
  assert.doesNotMatch(html, /<hr\/>/);
  assert.match(html, /Livre agora/);
});

test('Card 563 (UX-02b): HeroCarousel preserva pacotes quando existem e mantém TestModeNotice intacto', () => {
  const HeroCarousel = loadHeroCarousel();
  const html = renderToStaticMarkup(
    React.createElement(HeroCarousel, {
      slides: [{ ...baseSlide, packages: [{ minutes: 30, price_cents: 2500 }], price_per_minute_cents: 100 }],
      streams: false,
      demo: false,
    }),
  );
  assert.match(html, /30 min — R\$ 25/);
  assert.doesNotMatch(html, /1,00\/min/);
  const notice = fs.readFileSync(path.join(__dirname, '..', 'src', 'components', 'TestModeNotice.tsx'), 'utf8');
  assert.match(notice, /Pagamentos em modo de teste: nenhuma cobrança real\./);
});
