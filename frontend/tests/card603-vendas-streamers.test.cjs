/** Card 603: card de vendas por streamer (valores só para quem vê dinheiro, no máximo 5 à vista). */
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const jsx = (type, props) => ({ type, props: props ?? {} });

function render({ seesMoney, data, view = 'real' }) {
  const src = fs.readFileSync(path.join(__dirname, '../src/components/admin/StreamerSales.tsx'), 'utf8');
  const code = ts.transpileModule(src, { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2020 } }).outputText;
  const mod = { exports: {} };
  const asked = [];
  const named = (...names) => Object.fromEntries(names.map((n) => [n, n]));
  const mocks = {
    react: { useState: (init) => [typeof init === 'function' ? init() : init, () => {}] },
    'react/jsx-runtime': { jsx, jsxs: jsx, Fragment: 'Fragment' },
    'lucide-react': named('BarChart3', 'Info', 'Percent', 'Ticket', 'TrendingUp', 'Wallet'),
    '@/components/DateFilter': { default: 'DateFilter' },
    '@/components/ui': named('Alert', 'Field'),
    '@/lib/hooks': { useApi: (p) => { asked.push(p); return { data, error: null, reload() {} }; } },
    '@/lib/format': { moneyWithCents: (v) => `R$ ${(v / 100).toFixed(2)}` },
    '@/lib/useOrigin': { useOrigin: () => ({ view, setView() {} }) },
    '@/lib/useSeesMoney': { useSeesMoney: () => seesMoney },
    './charts': { ...named('BarList', 'KpiCard', 'VizCard'), SERIES: ['a', 'b', 'c', 'd', 'e'] },
    './common': { DataTable: 'DataTable' },
    './StreamerSales.module.css': { default: {} },
  };
  vm.runInNewContext(code, { exports: mod.exports, module: mod, require: (s) => mocks[s], URLSearchParams });
  const nodes = [];
  const walk = (node) => {
    if (Array.isArray(node)) return node.forEach(walk);
    if (!node || typeof node !== 'object') return;
    nodes.push(node);
    Object.values(node.props ?? {}).forEach(walk);
  };
  walk(mod.exports.default());
  const of = (type) => nodes.filter((n) => n.type === type);
  return { asked, of };
}

const sums = { sales_count: 3, net_paid_cents: 2700, commission_cents: 300, commission_paid_cents: 100, commission_due_cents: 100,
  commission_held_cents: 0, commission_forecast_cents: 100, owner_share_cents: 900, profit_cents: 1500 };
const data = { formula: 'f', note: 'n', totals: { ...sums, streamers_count: 1 },
  items: [{ ...sums, streamer_id: 's1', name: 'Fulana', status: 'active', commission_bps: 1000, coupon_code: 'FULANA10' }] };

test('com permissão: pede a origem escolhida e mostra lucro', () => {
  const { asked, of } = render({ seesMoney: true, data, view: 'test' });
  assert.match(asked[0], /^\/admin\/streamers\/sales-summary\?date_from=.*&view=test$/);
  assert.deepEqual(of('KpiCard').map((n) => n.props.label), ['Vendas com cupom', 'Pago pelos clientes', 'Comissão streamers', 'Lucro Time de Fora']);
  assert.equal(of('KpiCard')[3].props.value, 'R$ 15.00');
  assert.ok(of('BarList').every((n) => n.props.visible === 5));
  assert.equal(of('DataTable')[0].props.limit, 5);
  assert.equal(of('DataTable')[0].props.cols.length, 6);
});

test('sem permissão: só contagens, nenhum valor', () => {
  const { of } = render({ seesMoney: false, data });
  assert.deepEqual(of('KpiCard').map((n) => n.props.label), ['Vendas com cupom']);
  assert.equal(of('BarList').length, 1);
  assert.equal(of('BarList')[0].props.format(2), '2 vendas');
  assert.equal(of('DataTable')[0].props.cols.map((c) => c[0]).join(), 'Streamer,Vendas');
});

test('sem vendas no período mostra o estado vazio', () => {
  const { of } = render({ seesMoney: true, data: { ...data, items: [] } });
  assert.equal(of('DataTable').length, 0);
  assert.equal(of('KpiCard').length, 0);
});
