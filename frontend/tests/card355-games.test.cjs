const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function render(game) {
  const jsx = (type, props) => ({ type, props });
  const fallback = new Proxy({ __esModule: true, default: 'Component' }, { get: (obj, key) => obj[key] ?? key });
  const imports = {
    react: { useState: (v) => [v, () => {}], useRef: (v) => ({ current: v }), useEffect() {} },
    'react/jsx-runtime': { jsx, jsxs: jsx },
    '@/components/admin/common': { useAction: () => ({ busy: false, run() {} }) },
    '@/lib/auth': { useAuth: () => ({ me: null }) },
    '@/components/busy/Busy': { BusyButton: 'button' },
    '@/lib/consoleMethods': { canPublishDetectedGame: () => false, canStaffPublishGames: () => false },
  };
  const context = { exports: {}, require: (name) => imports[name] ?? fallback };
  vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src/components/LaunchScripts.tsx'), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText, context);
  return context.exports.GameOpening({ base: '/admin/consoles/c', game: { game_id: 'g', title: 'Jogo', steps: [], ...game },
    agentReady: true, account: null, jobLocked: false, onSaved() {} });
}
function nodes(tree) {
  if (Array.isArray(tree)) return tree.flatMap(nodes);
  if (!tree || typeof tree !== 'object') return [];
  return [tree, ...nodes(tree.props?.children)];
}

test('355: código do cadastro não apresenta reconhecimento nem aprovação sem detecção', () => {
  const all = nodes(render({ title_id: 'PPSA01547', detected_at: null, detection_approved_at: '2026-12-15' }));
  const pills = all.filter((n) => n.props?.map);
  assert.ok(pills.some((n) => Object.values(n.props.map).some((s) => s.includes('falta detectar'))));
  assert.ok(pills.every((n) => n.props.tone !== 'green'));
  assert.ok(all.some((n) => n.type === 'button' && n.props.children === 'Reconhecer jogo'));
});

test('355: detecção real apresenta reconhecimento e aguarda aprovação independente', () => {
  const pills = nodes(render({ title_id: 'PPSA01547', detected_at: '2026-12-15', detection_submitted_at: '2026-12-15' }))
    .filter((n) => n.props?.map);
  assert.ok(pills.some((n) => n.props.tone === 'green' && Object.values(n.props.map).includes('Reconhecido · PPSA01547')));
  assert.ok(pills.some((n) => n.props.tone === 'amber' && Object.values(n.props.map).includes('Aguardando a equipe')));
});
