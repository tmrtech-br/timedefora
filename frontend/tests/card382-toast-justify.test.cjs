const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

// Card 500 (T1): o dono decidiu (22/12) alinhar à esquerda; substitui a justificação do card 382.
test('Card 382/500: texto dos toasts é alinhado à esquerda no componente compartilhado', () => {
  const toasterSrc = fs.readFileSync(
    path.join(__dirname, '..', 'src', 'components', 'Toaster.tsx'),
    'utf8',
  );
  const globalsCss = fs.readFileSync(
    path.join(__dirname, '..', 'src', 'app', 'globals.css'),
    'utf8',
  );

  assert.match(toasterSrc, /className="toast-content"/);

  const ruleMatch = globalsCss.match(/\.toast-content\s*\{([^}]+)\}/);
  assert.ok(ruleMatch, 'regra CSS .toast-content deve existir em globals.css');
  assert.match(ruleMatch[1], /text-align:\s*start\s*;/);
  assert.doesNotMatch(ruleMatch[1], /hyphens:\s*auto/);
});
