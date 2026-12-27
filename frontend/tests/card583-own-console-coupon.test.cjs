const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const root = path.join(__dirname, '..', '..');
const coupons = fs.readFileSync(path.join(root, 'frontend', 'src', 'components', 'admin', 'Coupons.tsx'), 'utf8');
const streamers = fs.readFileSync(path.join(root, 'frontend', 'src', 'components', 'admin', 'Streamers.tsx'), 'utf8');
const labels = fs.readFileSync(path.join(root, 'frontend', 'src', 'lib', 'permissionsLabels.ts'), 'utf8');

test('Card 583: Coupons oferece teste em console para admin/operador autorizado', () => {
  assert.match(coupons, /\/admin\/coupons\/\$\{[^}]+\}\/console-check\?console_id=/);
  assert.match(coupons, /Testar em console/);
});

test('Card 583: Streamers exibe aviso de coincidencia no cadastro/detalhe e teste em console', () => {
  assert.match(streamers, /owner_match_labels/);
  assert.match(streamers, /\/admin\/streamers\/\$\{[^}]+\}\/console-check\?console_id=/);
  assert.match(streamers, /Testar em console/);
});

test('Card 583: novas rotas administrativas tem rotulo em portugues', () => {
  assert.match(labels, /'GET \/admin\/coupons\/\{cid\}\/console-check':/);
  assert.match(labels, /'GET \/admin\/streamers\/\{sid\}\/console-check':/);
});
