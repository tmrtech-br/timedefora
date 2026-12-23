const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const src = path.join(__dirname, '..', 'src');
const read = (file) => fs.readFileSync(path.join(src, file), 'utf8');

// Telas do jogador (páginas 1 a 5 da auditoria). Admin e proprietário são do card 503.
const PLAYER_CSS = [
  'app/globals.css', 'app/design.css', 'app/public.css',
  'app/checkout/[id]/checkout.module.css', 'app/jogos/[slug]/game-detail.module.css',
  'app/suporte/support.module.css', 'app/minhas-filas/queues.module.css',
  'components/BankSelect.module.css', 'components/DigitCodeField.module.css',
  'components/PsnLinkWizard.module.css', 'components/SessionRating.module.css',
  'components/SupportPanel.module.css', 'components/TitleCombobox.module.css',
  'components/VideoQualityPanel.module.css',
];
// Controle na tela, desenhos decorativos e telas de admin/proprietário ficam como estão.
const OUT_OF_SCOPE = /^\s*\.(csg|tg-|gamepad-vis|cal|mp-|owner-|review-|ce-|field-help)/;

test('T1: nada é justificado, fora as duas telas pedidas no card 504', () => {
  const found = [];
  for (const file of fs.readdirSync(src, { recursive: true }).map(String).filter((f) => /\.(css|tsx)$/.test(f))) {
    if (/PsAppLinkWizard/.test(file)) continue; // Card 504: "Vincular PlayStation App".
    for (const line of read(file).split(/\r?\n/)) {
      if (/(text-align|textAlign):\s*'?justify/.test(line) && !line.startsWith('.csg.justify-text')) found.push(`${file}: ${line.trim().slice(0, 80)}`);
    }
  }
  assert.deepEqual(found, []);
});

test('X1: "Pular para o conteúdo" usa o roxo escuro', () => {
  assert.match(read('app/globals.css'), /\.skip-link \{[^}]*background: var\(--purple2\)/);
});

test('X2: letras do jogador têm no mínimo 12 px', () => {
  const small = [];
  for (const file of PLAYER_CSS) {
    let selector = '';
    for (const line of read(file).split(/\r?\n/)) {
      if (line.includes('{')) selector = line;
      if (OUT_OF_SCOPE.test(selector)) continue;
      for (const [, value, unit] of line.matchAll(/font-size:\s*(\d*\.?\d+)(px|rem)/g)) {
        if (Number(value) * (unit === 'rem' ? 16 : 1) < 12) small.push(`${file}: ${line.trim().slice(0, 90)}`);
      }
    }
  }
  assert.deepEqual(small, []);
});

test('X3: botões têm 44 px só no celular', () => {
  const css = read('app/design.css');
  const start = css.indexOf('Card 500 (X3)');
  assert.ok(start > 0, 'bloco X3 existe');
  const block = css.slice(start);
  assert.match(block, /@media \(max-width: 760px\), \(max-width: 960px\) and \(max-height: 480px\)/);
  for (const selector of ['.btn', '.btn-card', '.btn-primary', '.btn-ghost', '.icon-btn', '.fav-btn', '.link-btn', '.hero-nav button', '.rent-cta-btn', '.date-input-toggle']) {
    assert.ok(block.includes(selector), selector);
  }
  assert.match(block, /min-height: 44px/);
});
