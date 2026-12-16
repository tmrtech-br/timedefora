const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const srcDir = path.join(__dirname, '..', 'src');
const sonyLoginFormPath = path.join(srcDir, 'components', 'SonyLoginForm.tsx');
const psnAccountsPath = path.join(srcDir, 'components', 'admin', 'PsnAccounts.tsx');
const ownerPsnPath = path.join(srcDir, 'components', 'owner', 'OwnerPsn.tsx');

test('Card 388: SonyLoginForm mantém campo URL de retorno compacto e preserva validação/segurança', () => {
  const formSrc = fs.readFileSync(sonyLoginFormPath, 'utf8');
  const adminSrc = fs.readFileSync(psnAccountsPath, 'utf8');
  const ownerSrc = fs.readFileSync(ownerPsnPath, 'utf8');

  // Componente compartilhado entre admin e portal do proprietário
  assert.match(adminSrc, /import SonyLoginForm from '@\/components\/SonyLoginForm';/);
  assert.match(ownerSrc, /import SonyLoginForm from '@\/components\/SonyLoginForm';/);

  // Rótulo e campo compacto (rows={1} e minHeight reduzido com rolagem vertical)
  assert.match(formSrc, /<Field label="URL completa de retorno da Sony">/);
  assert.match(formSrc, /<textarea[\s\S]*?rows=\{1\}/);
  assert.doesNotMatch(formSrc, /rows=\{3\}/);
  assert.match(formSrc, /minHeight:\s*42/);
  assert.match(formSrc, /overflowY:\s*'auto'/);

  // Preserva limite, obrigatoriedade, autoComplete="off" e não loga a URL sensível
  assert.match(formSrc, /maxLength=\{8192\}/);
  assert.match(formSrc, /\brequired\b/);
  assert.match(formSrc, /autoComplete="off"/);
  assert.doesNotMatch(formSrc, /console\.(log|info|warn|error|debug)/);
});
