const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const srcDir = path.join(__dirname, '..', 'src');
const consolesPath = path.join(srcDir, 'components', 'admin', 'Consoles.tsx');
const adminCssPath = path.join(srcDir, 'app', 'admin.css');
const commonPath = path.join(srcDir, 'components', 'admin', 'common.tsx');

test('Card 383: coluna Conta PSN alinha à esquerda indicador Cloud vinculado com pill ajustado ao texto e seletor de ações compacto', () => {
  const consolesSrc = fs.readFileSync(consolesPath, 'utf8');
  const adminCss = fs.readFileSync(adminCssPath, 'utf8');
  const commonSrc = fs.readFileSync(commonPath, 'utf8');

  // Coluna Conta PSN usa console-psn-cell e StatusPill para status Cloud
  assert.match(consolesSrc, /\['Conta PSN',\s*\(r\)\s*=>/);
  assert.match(consolesSrc, /className="console-psn-cell"/);
  // Card 489 (QA do dono): a célula mostra só o status curto; o detalhe Cloud fica na dica.
  assert.match(consolesSrc, /title=\{CLOUD_STATUS_LABEL\[cb\.status\]\}>\{cb\.psapp_ready \? 'Vinculada' : 'Sem vínculo'\}/);

  // CSS alinha à esquerda o indicador e impede que o pill estique na largura toda da coluna
  assert.match(adminCss, /\.console-psn-cell\s*\{[^}]*align-items:\s*flex-start;[^}]*text-align:\s*left;/);
  assert.match(adminCss, /\.console-psn-cell\s+\.pill\s*\{[^}]*width:\s*fit-content;[^}]*max-width:\s*100%;[^}]*padding:\s*3px 10px;/);

  // Coluna Ações mantém DropdownActions dentro de .console-actions com rótulo acessível
  assert.match(consolesSrc, /className="console-actions"/);
  assert.match(consolesSrc, /const menu = \(cloudAction: DropdownActionItem \| null\) => <DropdownActions label=\{`Ações de \$\{String\(r\.name\)\}`\}/);
  assert.match(commonSrc, /aria-haspopup="menu"/);
  assert.match(commonSrc, /aria-label=\{label\}/);

  // Seletor de ações na grid de consoles não estica para 100% da coluna
  assert.match(adminCss, /\.table td \.console-actions > \.dropdown-actions\s*\{[^}]*width:\s*auto;[^}]*max-width:\s*100%;/);
  assert.match(adminCss, /\.table td \.console-actions > \.dropdown-actions \.dropdown-actions-select\s*\{[^}]*width:\s*auto;[^}]*max-width:\s*100%;/);
});
