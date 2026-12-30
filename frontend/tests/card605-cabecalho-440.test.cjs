// Card 605: cabeçalho a 440 px — evita nome espremido (~1,6 px) e avatar descentralizado entre 431 e 480 px.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const designCssPath = path.join(__dirname, '..', 'src', 'app', 'design.css');
const globalsCssPath = path.join(__dirname, '..', 'src', 'app', 'globals.css');

test('Card 605: faixa até 480 px oculta o nome do usuário e centraliza o avatar em alvo 44x44', () => {
  const designCss = fs.readFileSync(designCssPath, 'utf8');
  const compactMatch = designCss.match(/@media\s*\(max-width:\s*480px\)\s*\{([\s\S]*?)\n\}/);
  assert.ok(compactMatch, 'bloco @media (max-width: 480px) deve existir em design.css para cobrir 440 px e 480 px');

  const compactBlock = compactMatch[1];
  assert.match(compactBlock, /\.topbar\s+\.account\s+\.user-chip\s*\{[^}]*flex-shrink:\s*0/);
  assert.match(compactBlock, /\.topbar\s+\.account\s+\.user-chip\s*\{[^}]*min-width:\s*44px/);
  assert.match(compactBlock, /\.topbar\s+\.account\s+\.user-chip\s*\{[^}]*min-height:\s*44px/);
  assert.match(compactBlock, /\.topbar\s+\.account\s+\.user-chip\s*\{[^}]*padding:\s*3px/);
  assert.match(compactBlock, /\.topbar\s+\.account\s+\.user-chip\s*\{[^}]*gap:\s*0/);
  assert.match(compactBlock, /\.topbar\s+\.account\s+\.user-chip\s*\{[^}]*justify-content:\s*center/);
  assert.match(compactBlock, /\.topbar\s+\.account\s+\.user-chip\s*>\s*span:not\(\.avatar\)\s*\{\s*display:\s*none;\s*\}/);

  // Não deve sobrar bloco órfão de 430 px duplicando a regra antiga.
  assert.doesNotMatch(designCss, /@media\s*\(max-width:\s*430px\)/, 'bloco antigo de 430 px deve ser substituído por 480 px');
});

test('Card 605: reduz o espaçamento de .topbar .account até 560 px (antes de 420 px) para evitar nome espremido logo acima de 480 px', () => {
  const designCss = fs.readFileSync(designCssPath, 'utf8');
  const midIdx = designCss.search(/@media\s*\(max-width:\s*560px\)\s*\{/);
  const tightIdx = designCss.search(/@media\s*\(max-width:\s*420px\)\s*\{\s*\r?\n\s*html:not\(:has\(\.play-area\)\)\s*\.topbar/);
  assert.ok(midIdx > 0, 'bloco @media (max-width: 560px) deve existir em design.css');
  assert.ok(tightIdx > midIdx, '@media (max-width: 560px) deve vir antes de @media (max-width: 420px) para preservar gap: 6px até 420 px');

  const midMatch = designCss.slice(midIdx).match(/@media\s*\(max-width:\s*560px\)\s*\{([\s\S]*?)\n\}/);
  assert.ok(midMatch);
  assert.match(midMatch[1], /\.topbar\s+\.account\s*\{[^}]*gap:\s*8px/);

  // Mantém a centralização vertical da inicial e o alinhamento central na pílula em todas as larguras.
  const globalsCss = fs.readFileSync(globalsCssPath, 'utf8');
  assert.match(globalsCss, /\.user-chip\s*\{[^}]*align-items:\s*center/);
  assert.match(globalsCss, /\.avatar\s*\{[^}]*place-items:\s*center;[^}]*line-height:\s*1;/);
});
