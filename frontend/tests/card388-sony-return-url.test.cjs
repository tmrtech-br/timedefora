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
  // Cards 386/387: o proprietário usa o assistente compartilhado, que mantém o mesmo campo compacto e seguro
  const wizardSrc = fs.readFileSync(path.join(__dirname, '../src/components/PsnLinkWizard.tsx'), 'utf8');
  const wizardCss = fs.readFileSync(path.join(__dirname, '../src/components/PsnLinkWizard.module.css'), 'utf8');
  assert.match(ownerSrc, /<PsnLinkWizard scope="owner"/);
  assert.match(wizardSrc, /<textarea[\s\S]*?rows=\{1\}/);
  assert.match(wizardSrc, /maxLength=\{8192\}/);
  assert.match(wizardSrc, /autoComplete="off"/);
  assert.match(wizardCss, /min-height:\s*42px/);
  assert.doesNotMatch(wizardSrc, /console\.(log|info|warn|error|debug)/);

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
