const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const root = path.join(__dirname, '..', '..');
const labels = fs.readFileSync(path.join(root, 'frontend', 'src', 'lib', 'adminLabels.ts'), 'utf8');

test('A17: toda ação de auditoria gravada pela API tem rótulo em português', () => {
  const missing = new Set();
  const app = path.join(root, 'backend', 'app');
  for (const file of fs.readdirSync(app, { recursive: true }).map(String).filter((f) => f.endsWith('.py'))) {
    for (const [, action] of fs.readFileSync(path.join(app, file), 'utf8').matchAll(/audit_event\(\s*[a-z_]+,\s*'([a-z_]+\.[a-z_0-9.]*[a-z0-9])'/g)) {
      if (!labels.includes(`'${action}':`)) missing.add(action);
    }
  }
  assert.deepEqual([...missing], []);
});
