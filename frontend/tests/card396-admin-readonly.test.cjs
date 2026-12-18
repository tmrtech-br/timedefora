const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const read = (f) => fs.readFileSync(path.join(__dirname, '../src/components/admin', f), 'utf8');

test('console de proprietário: dados, conexão, horário, testes e histórico ficam somente leitura; o agente continua editável', () => {
  const src = read('Consoles.tsx');
  assert.match(src, /const ownerReadOnly = Boolean\(c\.owner_user_id\)/);
  assert.equal((src.match(/<fieldset disabled=\{ownerReadOnly\} className="owner-readonly-fieldset">/g) || []).length, 5);
  // o seletor de agente do proprietário fica FORA dos fieldsets desabilitados
  const section = src.slice(src.indexOf('title="Método de conexão e transmissão"'));
  assert.ok(section.indexOf('Agente autorizado para o proprietário') < section.indexOf('<fieldset disabled={ownerReadOnly}'));
  assert.match(src, /\{!ownerReadOnly && <ConsoleFormFooter/);
  assert.match(src, /post\(`\/admin\/consoles\/\$\{c\.id\}\/status`/);   // manutenção continua disponível
});

test('aprovações mostra o alerta de console sem agente', () => {
  const src = read('OwnerReviews.tsx');
  assert.match(src, /\/admin\/owner-reviews\/agent-pending/);
  assert.match(src, /<NoAgentAlert \/>/);
});
