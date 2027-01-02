'use strict';
// Card 687: linha somente leitura "Saldo Stripe (teste)" na Visão geral, restrita a superadmin.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
const jsxRuntime = require('react/jsx-runtime');
const { renderToStaticMarkup } = require('react-dom/server');

const rowSrc = fs.readFileSync(path.join(__dirname, '../src/components/admin/StripeBalanceRow.tsx'), 'utf8');
const overviewSrc = fs.readFileSync(path.join(__dirname, '../src/app/admin/page.tsx'), 'utf8');

const realMoney = new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'BRL' });

function renderStripeRow({ me, apiState }) {
  const compiled = ts.transpileModule(rowSrc, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2020 },
  }).outputText;
  const apiCalls = [];
  const mocks = {
    'react/jsx-runtime': jsxRuntime,
    'lucide-react': { Landmark: () => null },
    '@/lib/auth': { useAuth: () => ({ me }) },
    '@/lib/format': { moneyWithCents: (cents) => (cents == null ? '—' : realMoney.format(cents / 100)) },
    '@/lib/hooks': {
      useApi: (endpoint, intervalMs) => {
        apiCalls.push({ endpoint, intervalMs });
        return apiState;
      },
    },
  };
  const exports = {};
  vm.runInNewContext(compiled, { exports, require: (name) => mocks[name] });
  const element = exports.StripeBalanceRow();
  const html = element ? renderToStaticMarkup(element) : '';
  return { html, apiCalls };
}

test('Card 687: superadmin vê Disponível, Pendente e etiqueta Teste em BRL, somente leitura', () => {
  const { html, apiCalls } = renderStripeRow({
    me: { roles: ['superadmin'] },
    apiState: {
      data: {
        status: 'ok',
        mode: 'test',
        payments_live: false,
        currency: 'BRL',
        available_cents: 12540,
        pending_cents: 3400,
        connect_reserved_cents: null,
        cached: false,
        checked_at: '2027-01-02T12:00:00Z',
      },
      error: null,
      loading: false,
    },
  });

  assert.deepEqual(apiCalls, [{ endpoint: '/admin/stripe-balance', intervalMs: 60_000 }]);
  assert.match(html, /Saldo Stripe \(teste\)/);
  assert.match(html, /Teste/);
  assert.match(html, /Somente leitura/);
  assert.match(html, /Disponível/);
  assert.match(html, /125,40/);
  assert.match(html, /Pendente/);
  assert.match(html, /34,00/);
  assert.doesNotMatch(html, /Reservado para Connect/);
  assert.doesNotMatch(html, /<(button|a|form|input|select)\b/i);
});

test('Card 687: exibe Reservado para Connect quando presente na resposta', () => {
  const { html } = renderStripeRow({
    me: { roles: ['superadmin'] },
    apiState: {
      data: {
        status: 'ok',
        mode: 'test',
        payments_live: false,
        currency: 'BRL',
        available_cents: 10000,
        pending_cents: 2500,
        connect_reserved_cents: 5000,
        cached: true,
        checked_at: '2027-01-02T12:00:00Z',
      },
      error: null,
      loading: false,
    },
  });

  assert.match(html, /Reservado para Connect/);
  assert.match(html, /50,00/);
});

test('Card 687: falha segura exibe indisponível para status unavailable ou erro de rede', () => {
  const unavailable = renderStripeRow({
    me: { roles: ['superadmin'] },
    apiState: {
      data: {
        status: 'unavailable',
        mode: 'test',
        payments_live: false,
        currency: 'BRL',
        available_cents: null,
        pending_cents: null,
        connect_reserved_cents: null,
        cached: false,
        checked_at: '2027-01-02T12:00:00Z',
      },
      error: null,
      loading: false,
    },
  });
  assert.match(unavailable.html, /Saldo Stripe \(teste\)/);
  assert.match(unavailable.html, /Teste/);
  assert.match(unavailable.html, /indisponível/i);

  const errored = renderStripeRow({
    me: { roles: ['superadmin'] },
    apiState: { data: null, error: new Error('timeout'), loading: false },
  });
  assert.match(errored.html, /indisponível/i);
});

test('Card 687: admin comum, operador, cliente e anônimo não veem nem consultam o saldo', () => {
  for (const me of [{ roles: ['admin'] }, { roles: ['operator'] }, { roles: ['client'] }, null]) {
    const { html, apiCalls } = renderStripeRow({
      me,
      apiState: { data: null, error: null, loading: false },
    });
    assert.equal(html, '');
    assert.deepEqual(apiCalls, [{ endpoint: null, intervalMs: 60_000 }]);
  }
});

test('Card 687: Visão geral monta StripeBalanceRow separado sem somar com receita', () => {
  assert.match(overviewSrc, /import \{ StripeBalanceRow \} from '@\/components\/admin\/StripeBalanceRow';/);
  assert.match(overviewSrc, /<StripeBalanceRow \/>/);
  assert.doesNotMatch(overviewSrc, /stripe-balance|available_cents|pending_cents|connect_reserved_cents/);
});
