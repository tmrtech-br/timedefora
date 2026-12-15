const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ts = require('typescript');

function harness() {
  const effects = [];
  const window = new EventTarget();
  const context = { exports: {}, window, CustomEvent,
    require: (name) => {
      assert.equal(name, 'react');
      return { useEffect: (effect) => effects.push(effect) };
    } };
  vm.runInNewContext(ts.transpileModule(fs.readFileSync('src/lib/detectionRefresh.ts', 'utf8'),
    { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, context);
  return { ...context.exports, effects };
}

for (const role of ['admin', 'owner']) {
  test(`${role}: aprovação atualiza status sem recarregar a página e limpa listener`, async () => {
    const { useDetectionRefresh, notifyDetectionChanged, effects } = harness();
    let status = 'Aguardando detecção';
    let requests = 0;
    useDetectionRefresh('console-338', async () => {
      requests++;
      status = 'Detecção aprovada';
    });
    const cleanup = effects[0]();
    notifyDetectionChanged('outro-console');
    assert.equal(status, 'Aguardando detecção');
    notifyDetectionChanged('console-338');
    assert.equal(status, 'Detecção aprovada');
    assert.equal(requests, 1);
    cleanup();
    notifyDetectionChanged('console-338');
    assert.equal(requests, 1);
  });
}

test('admin e proprietário assinam atualização e consultam aprovação de outra sessão', () => {
  const admin = fs.readFileSync('src/components/admin/Consoles.tsx', 'utf8');
  const owner = fs.readFileSync('src/components/owner/OwnerGames.tsx', 'utf8');
  assert.match(admin, /useDetectionRefresh\(c.id, assignments.reload\)/);
  assert.match(admin, /date_from=\$\{now\}`,[ ]*5000/);
  assert.match(owner, /useDetectionRefresh\(current\?\.id, games.reload\)/);
  assert.match(owner, /\/games` : null,[ ]*5000/);
});

test('salvamento e revisão bem sucedidos notificam antes de refazer consulta local', () => {
  const source = fs.readFileSync('src/components/LaunchScripts.tsx', 'utf8');
  assert.match(source, /const handleSaved = useCallback\(async \(\) => \{\s*notifyDetectionChanged\(base.split\('\/'\).at\(-1\)!\);\s*await reloadData\(\)/);
});
