'use strict';
// Card 674: o filtro de situacao de Candidaturas abre em "Todas" e continua filtravel.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const jsx = (type, props) => ({ type, props: props || {} });

function walk(node, fn) {
  if (node == null || typeof node !== 'object') return;
  if (Array.isArray(node)) { for (const item of node) walk(item, fn); return; }
  fn(node);
  if (node.props?.children !== undefined) walk(node.props.children, fn);
}

function loadApplications() {
  const states = [];
  let idx = 0;
  const react = {
    useState: (init) => {
      const i = idx++;
      if (!(i in states)) states[i] = typeof init === 'function' ? init() : init;
      return [states[i], (v) => { states[i] = typeof v === 'function' ? v(states[i]) : v; }];
    },
  };
  const src = fs.readFileSync(path.join(__dirname, '../src/components/admin/StreamerApplications.tsx'), 'utf8');
  const { outputText } = ts.transpileModule(src, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  });
  const mocks = {
    react,
    'react/jsx-runtime': { jsx, jsxs: jsx, Fragment: 'Fragment' },
    'next/link': { default: 'Link' },
    '@/components/busy/Busy': { BusyButton: 'BusyButton' },
    '@/components/ui': { Alert: 'Alert', BlockError: 'BlockError', Field: 'Field', Modal: 'Modal', Skeleton: 'Skeleton', Switch: 'Switch' },
    '@/lib/api': { ApiError: Error, del: async () => ({}), post: async () => ({}) },
    '@/lib/auth': { useAuth: () => ({ me: null }) },
    '@/lib/format': { dateTime: (v) => String(v ?? '') },
    '@/lib/hooks': { useApi: () => ({ data: [], error: null, reload: async () => {} }) },
    '@/lib/streamerApplication': { AUDIENCES: [], PLATFORMS: [], labelOf: () => '', maskName: (v) => v, maskWhatsapp: (v) => v },
    './common': {
      DataTable: 'DataTable',
      DropdownActions: 'DropdownActions',
      FilterBar: 'FilterBar',
      need: () => {},
      useAction: () => ({ run: async (fn) => { await fn(); }, msg: null, busy: false }),
      useAsk: () => [async () => '', null],
    },
    './RejectionReasons': { REASONS: '/x', REJECTION_REASONS_PATH: '/x', canManageRejectionReasons: () => false },
    './StreamerApplications.module.css': { default: {} },
  };
  const mod = { exports: {} };
  vm.runInNewContext(outputText, {
    exports: mod.exports, module: mod, Promise, String, Number, Boolean, Array, Object,
    require: (spec) => { if (spec in mocks) return mocks[spec]; throw new Error(`Unmocked import ${spec}`); },
  });
  return { Component: mod.exports.default, reset: () => { idx = 0; } };
}

const row = (id, status) => ({ id, name: `Pessoa ${id}`, email: `${id}@exemplo.com`, status });
const ROWS = [row('a', 'new'), row('b', 'review'), row('c', 'approved'), row('d', 'rejected'), row('e', 'duplicate')];
const props = { rows: ROWS, error: null, reload: () => {}, onChanged: () => {}, onStreamer: () => {} };

function find(tree, type) {
  let found = null;
  walk(tree, (n) => { if (!found && n.type === type) found = n; });
  return found;
}

test('Card 674: o filtro de situacao abre em Todas e lista todas as candidaturas', () => {
  const { Component } = loadApplications();
  const tree = Component(props);
  assert.equal(find(tree, 'select').props.value, '');
  assert.deepEqual(find(tree, 'DataTable').props.rows.map((r) => r.id), ['a', 'b', 'c', 'd', 'e']);
});

test('Card 674: continua possivel filtrar por situacao', () => {
  const { Component, reset } = loadApplications();
  const select = find(Component(props), 'select');
  select.props.onChange({ target: { value: 'review' } });
  reset();
  const tree = Component(props);
  assert.equal(find(tree, 'select').props.value, 'review');
  assert.deepEqual(find(tree, 'DataTable').props.rows.map((r) => r.id), ['b']);
});
