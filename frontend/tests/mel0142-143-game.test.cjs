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

function render(quote, description = game.description) {
  let state = 0;
  const states = { 0: '', 2: '30', 3: 'queue', 10: quote && { key: 'minutes=30&mode=queue', value: quote } };
  const empty = () => null;
  const format = compile('lib/format.ts', require);
  const Page = compile('app/jogos/[slug]/page.tsx', id => {
    if (id === 'react') return { ...React, useEffect: () => {}, useState: initial => [state in states ? states[state++] : (state++, typeof initial === 'function' ? initial() : initial), () => {}] };
    if (id === 'next/navigation') return { useParams: () => ({ slug: game.slug }), useRouter: () => ({ push: () => {} }) };
    if (id === 'next/link') return { __esModule: true, default: ({ children, href }) => React.createElement('a', { href }, children) };
    if (id.endsWith('.module.css')) return { __esModule: true, default: { description: 'game-description', agenda: 'booking-agenda' } };
    if (id === '@/lib/hooks') return { useApi: () => ({ data: { ...game, description } }), useServerClock: () => () => Date.parse(game.availability.server_time) };
    if (id === '@/lib/auth') return { useAuth: () => ({ me: { email_verified: true } }) };
    if (id === '@/lib/features') return { useFeatures: () => ({}) };
    if (id === '@/lib/format') return format;
    if (id === '@/lib/bookingDuration.mjs') return { MINIMUM_BOOKING_MINUTES: 10, validBookingMinutes: n => Number.isInteger(n) && n >= 10 };
    if (id === '@/lib/gamePreview') return { getGamePreview: () => null };
    if (id === '@/lib/api') return { ApiError: Error };
    if (id === '@/components/ui') return { Field: ({ children }) => children, Alert: ({ children }) => children, ErrorBox: empty };
    if (id === '@/components/busy/Busy') return { BusyOverlay: empty, BusyButton: ({ busy, busyLabel, children, ...props }) => React.createElement('button', props, children) };
    if (id.startsWith('@/components/')) return { __esModule: true, default: empty };
    return require(id);
  }).default;
  return renderToStaticMarkup(React.createElement(Page));
}
const quote = { available: true, starts_at: '2099-01-01T15:30:00Z', ends_at: '2099-01-01T16:00:00Z', console_name: 'PS5-QA', timezone: 'America/Fortaleza', price_cents: 1500 };

test('MEL-0142 descrição mantém conteúdo e parágrafos com estilo restrito ao corpo', () => {
  for (const description of ['Resumo curto.', game.description]) {
    const html = render(quote, description);
    assert.ok(html.includes(description));
    assert.match(html, /<p class="game-description"[^>]*>/);
    assert.doesNotMatch(html, /<h1[^>]*game-description/);
  }
});
test('MEL-0143 agenda mantém quatro valores e quatro ícones decorativos', () => {
  const html = render(quote);
  const agenda = html.match(/<dl class="kv small booking-agenda">([\s\S]*?)<\/dl>/)?.[1];
  assert.ok(agenda);
  assert.equal((agenda.match(/<svg /g) || []).length, 4);
  assert.equal((agenda.match(/aria-hidden="true"/g) || []).length, 4);
  for (const text of ['Próximo horário disponível', 'Término', 'Console', 'Fuso da agenda', 'PS5-QA', '01/01/2099, 12:30', '01/01/2099, 13:00', 'Horário de Brasília']) assert.ok(agenda.includes(text), text);
});
test('MEL-0143 carregamento e indisponibilidade não exibem valores obsoletos', () => {
  const loading = render(null);
  assert.match(loading, /Consultando próximo horário disponível/);
  assert.doesNotMatch(loading, /booking-agenda/);
  const unavailable = render({ available: false, message: 'Sem horário disponível.' });
  assert.match(unavailable, /Sem horário disponível/);
  assert.doesNotMatch(unavailable, /booking-agenda/);
  assert.match(unavailable, /disabled=""[^>]*>Reservar e ir para o pagamento/);
});
