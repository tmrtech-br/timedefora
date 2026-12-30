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

function renderSidebar({ me = null, loading = false, collapsed = false } = {}) {
  const mod = loadTs('components/AppShell.tsx', {
    'next/link': { __esModule: true, default: linkStub },
    'next/navigation': {
      usePathname: () => '/como-funciona',
      useRouter: () => ({ push() {} }),
      useSearchParams: () => new URLSearchParams(),
    },
    'lucide-react': lucideStub,
    '@/lib/auth': { useAuth: () => ({ me, loading, logout: async () => {} }), isStaff: () => false },
    '@/lib/features': { useFeatures: () => ({ controls_menu_enabled: true }) },
    '@/lib/touch-prefs': { useTouchDevice: () => false },
    '@/lib/streamerPortal.mjs': {
      sidebarPortalEntry: () => ({ href: '/alugue-seu-console', label: 'Alugue seu console', kind: 'cta' }),
    },
    '@/lib/useStreamerAccess': { useStreamerAccess: () => ({ linked: null, data: null, error: null, loading: false, reload: async () => {} }) },
    '@/components/Toaster': { __esModule: true, default: ({ children }) => children },
    '@/components/LogoIcon': { __esModule: true, default: () => null },
    '@/components/TestModeNotice': { __esModule: true, default: () => null },
    '@/components/UserAvatar': { __esModule: true, default: () => null },
  });
  return renderToStaticMarkup(
    React.createElement(mod.Sidebar, { open: true, collapsed, onToggle() {}, onNavigate() {} }),
  );
}

function extractSidebarGroups(html) {
  const nav = html.slice(html.indexOf('<nav id="player-sections"'), html.indexOf('</nav>'));
  const desktopStart = nav.indexOf('<a href="/jogos"');
  assert.ok(desktopStart > 0, 'início do menu desktop deve existir após o bloco mobile-only');
  const desktopNav = nav.slice(desktopStart);
  const groups = desktopNav.split('<div class="side-divider"></div>').map((part) =>
    [...part.matchAll(/<a href="([^"]+)"[^>]*aria-label="([^"]+)"[^>]*>[\s\S]*?<\/a>/g)].map((m) => ({
      href: m[1],
      ariaLabel: m[2],
      html: m[0],
    })),
  );
  return groups;
}

test('Card 563 (UX-10): visitante vê cadeado discreto e sr-only nos 5 atalhos autenticados preservando 3 grupos sem title redundante', () => {
  const html = renderSidebar({ me: null, loading: false });
  const groups = extractSidebarGroups(html);
  assert.deepEqual(
    groups.map((g) => g.map((item) => item.ariaLabel)),
    [
      ['Catálogo', 'Minhas filas, requer login', 'Sessões, requer login'],
      ['Perfil, requer login'],
      ['Configurações, requer login', 'Teclado e mouse, requer login'],
    ],
  );
  const all = groups.flat();
  const catalog = all.find((item) => item.href === '/jogos');
  assert.doesNotMatch(catalog.html, /requer login|side-lock|data-icon="Lock"|title=/);
  for (const href of ['/minhas-filas', '/sessoes', '/perfil', '/configuracoes', '/controles']) {
    const item = all.find((x) => x.href === href);
    assert.ok(item, `link ${href} deve existir`);
    assert.match(item.html, /<span class="sr-only">, requer login<\/span>/, href);
    assert.match(item.html, /class="side-lock"[^>]*aria-hidden="true"[^>]*data-icon="Lock"/, href);
    assert.doesNotMatch(item.html, /\stitle=/, `${href} não deve ter title redundante`);
  }
});

test('Card 563 (UX-10 / RV812): menu recolhido exibe title com dica acessível e menu expandido omite title', () => {
  const expanded = extractSidebarGroups(renderSidebar({ me: null, loading: false, collapsed: false })).flat();
  for (const item of expanded) {
    assert.doesNotMatch(item.html, /\stitle=/, `expandido não deve ter title em ${item.href}`);
  }
  const collapsed = extractSidebarGroups(renderSidebar({ me: null, loading: false, collapsed: true })).flat();
  for (const item of collapsed) {
    assert.match(item.html, new RegExp(`title="${item.ariaLabel}"`), `recolhido deve ter title="${item.ariaLabel}" em ${item.href}`);
  }
});

test('Card 563 (UX-10 / RV812): durante carregamento da sessão (loading=true) não exibe cadeado nem aviso de login', () => {
  const html = renderSidebar({ me: null, loading: true });
  assert.doesNotMatch(html, /side-lock|data-icon="Lock"|requer login/);
  assert.match(html, /aria-label="Minhas filas"/);
  assert.match(html, /aria-label="Perfil"/);
  assert.match(html, /aria-label="Teclado e mouse"/);
});

test('Card 563 (UX-10): usuário autenticado não vê cadeado nem aviso de login na barra lateral', () => {
  const html = renderSidebar({
    me: { id: 'u1', username: 'jogador', full_name: 'Jogador', roles: ['client'], unread_notifications: 0 },
    loading: false,
  });
  assert.doesNotMatch(html, /side-lock|data-icon="Lock"|requer login/);
  assert.match(html, /aria-label="Minhas filas"/);
  assert.match(html, /aria-label="Perfil"/);
  assert.match(html, /aria-label="Teclado e mouse"/);
});

test('Card 563 (UX-08 residual): links do drawer móvel têm min-height >= 44px e regra morta de 32px foi removida', () => {
  const css = fs.readFileSync(path.join(__dirname, '..', 'src', 'app', 'design.css'), 'utf8');
  const drawerBlock = css.match(/@media \(max-width: 1024px\)\s*\{([\s\S]*?)\n\}/);
  assert.ok(drawerBlock, 'bloco @media (max-width: 1024px) deve existir em design.css');
  assert.match(drawerBlock[1], /\.side-links a\s*\{[^}]*min-height:\s*44px/);
  assert.doesNotMatch(css, /\.hero-dots button\s*\{\s*min-width:\s*32px;\s*\}/);
});
