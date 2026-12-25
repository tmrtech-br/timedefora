const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
const game = require('../e2e/fixtures/mel0142-143-game.json');

function compile(file, requireModule) {
  const exports = {};
  const code = ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src', file), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText;
  vm.runInNewContext(code, { exports, require: requireModule, URLSearchParams });
  return exports;
}

function renderGamePage({ adultConfirmed, confirmAdult = false, quote }) {
  let state = 0;
  // useState order in GamePage:
  // 0: queueDate, 1: preview, 2: minutes, 3: selectedMode, 4..7: start/end dates & times,
  // 8: coupon, 9: showPolicy, 10: quoteResult, 11: busy, 12: err, 13: fav, 14: favBusy,
  // 15: failedArt, 16: confirmAdult
  const states = {
    0: '',
    2: '30',
    3: 'queue',
    10: quote && { key: 'minutes=30&mode=queue', value: quote },
    16: confirmAdult,
  };
  const empty = () => null;
  const format = compile('lib/format.ts', require);
  const ui = compile('components/ui.tsx', (id) => {
    if (id === 'react') return React;
    if (id.endsWith('.module.css')) return { __esModule: true, default: { switchRow: 'settings-switch-row', toggle: 'settings-toggle' } };
    if (id === '@/lib/api') return { ApiError: Error, safeErrorMessage: (e) => String(e) };
    if (id === './Toaster') return { SystemAlert: empty, InlineNotice: empty, updateNoticeDialog: () => {} };
    return require(id);
  });
  const Page = compile('app/jogos/[slug]/page.tsx', (id) => {
    if (id === 'react') {
      return {
        ...React,
        useEffect: () => {},
        useState: (initial) => [
          state in states ? states[state++] : (state++, typeof initial === 'function' ? initial() : initial),
          () => {},
        ],
      };
    }
    if (id === 'next/navigation') return { useParams: () => ({ slug: game.slug }), useRouter: () => ({ push: () => {} }) };
    if (id === 'next/link') return { __esModule: true, default: ({ children, href }) => React.createElement('a', { href }, children) };
    if (id.endsWith('.module.css')) return { __esModule: true, default: { description: 'game-description', agenda: 'booking-agenda', bookingGrid: 'booking-grid', adultConsent: 'adult-consent' } };
    if (id === '@/lib/hooks') return { useApi: () => ({ data: game }), useServerClock: () => () => Date.parse(game.availability.server_time) };
    if (id === '@/lib/auth') return { useAuth: () => ({ me: { email_verified: true, adult_confirmed: adultConfirmed }, refresh: async () => {} }) };
    if (id === '@/lib/features') return { useFeatures: () => ({}) };
    if (id === '@/lib/format') return format;
    if (id === '@/lib/bookingDuration.mjs') return { MINIMUM_BOOKING_MINUTES: 10, MINIMUM_DURATION_MESSAGE: 'Mínimo 10 min.', validBookingMinutes: (n) => Number.isInteger(n) && n >= 10 };
    if (id === '@/lib/gamePreview') return { getGamePreview: () => null };
    if (id === '@/lib/api') return { ApiError: Error };
    if (id === '@/components/ui') return { Field: ({ children }) => children, Alert: ({ children }) => children, ErrorBox: empty, Skeleton: empty, Switch: ui.Switch };
    if (id === '@/components/busy/Busy') return { BusyOverlay: empty, BusyButton: ({ busy, busyLabel, children, ...props }) => React.createElement('button', props, children) };
    if (id.startsWith('@/components/')) return { __esModule: true, default: empty };
    return require(id);
  }).default;
  return renderToStaticMarkup(React.createElement(Page));
}

const quote = {
  available: true,
  starts_at: '2099-01-01T15:30:00Z',
  ends_at: '2099-01-01T16:00:00Z',
  console_name: 'PS5-QA',
  timezone: 'America/Fortaleza',
  price_cents: 1500,
};

test('Card 443: declaracao 18+ em /jogos/[slug] usa Switch padrao, preserva texto e obrigatoriedade', () => {
  const uncheckedHtml = renderGamePage({ adultConfirmed: false, confirmAdult: false, quote });

  assert.match(uncheckedHtml, /<span class="switch-field adult-consent">/);
  assert.match(uncheckedHtml, /<input type="checkbox" role="switch" class="switch settings-toggle"\/?>/);
  assert.ok(
    uncheckedHtml.includes('<span>Declaro ter <b>18 anos ou mais</b> (a contratação é exclusiva para maiores de 18 anos).</span>'),
    'Texto exato da declaração 18+ deve ser preservado',
  );
  assert.doesNotMatch(
    uncheckedHtml,
    /<label class="check"><input type="checkbox"/,
    'Não deve usar checkbox nativo .check para a declaração 18+',
  );
  assert.match(
    uncheckedHtml,
    /<button class="btn primary block" disabled="">Reservar e ir para o pagamento<\/button>/,
    'Botão de reserva deve permanecer desabilitado sem aceite 18+',
  );

  const checkedHtml = renderGamePage({ adultConfirmed: false, confirmAdult: true, quote });
  assert.match(checkedHtml, /<input type="checkbox" role="switch" class="switch settings-toggle" checked=""\/?>/);
  assert.match(
    checkedHtml,
    /<button class="btn primary block">Reservar e ir para o pagamento<\/button>/,
    'Botão de reserva deve habilitar quando 18+ está marcado e há cotação disponível',
  );
});

test('Card 443: usuario ja confirmado 18+ nao exibe o switch e pode reservar normalmente', () => {
  const html = renderGamePage({ adultConfirmed: true, quote });
  assert.doesNotMatch(html, /Declaro ter/);
  assert.doesNotMatch(html, /adult-consent/);
  assert.match(html, /<button class="btn primary block">Reservar e ir para o pagamento<\/button>/);
});

test('Card 443: CSS do item 18+ define alinhamento e quebra limpa para desktop e celular', () => {
  const css = fs.readFileSync(path.join(__dirname, '../src/app/jogos/[slug]/game-detail.module.css'), 'utf8');
  assert.match(css, /\.adultConsent\s*\{[^}]*width:\s*100%/);
  assert.match(css, /\.adultConsent\s*>\s*label\s*\{[^}]*align-items:\s*center/);
  assert.match(css, /\.adultConsent\s*>\s*label\s*>\s*span\s*\{[^}]*min-width:\s*0/);
  assert.match(css, /\.adultConsent\s*>\s*label\s*>\s*span\s*\{[^}]*overflow-wrap:\s*break-word/);
});
