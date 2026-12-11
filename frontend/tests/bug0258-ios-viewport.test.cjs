// BUG #258: no iPhone 13 a página ficava maior que a área visível.
// Causas: (1) campos de texto com 14px fazem o Safari do iOS dar zoom ao focar (abaixo de 16px) e a
// página não volta ao tamanho; (2) alturas em 100vh no iOS valem a tela sem a barra do Safari.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const css = (name) => fs.readFileSync(path.join(__dirname, '..', 'src', 'app', name), 'utf8');

function rule(source, selector) {
  const i = source.indexOf(selector + ' {');
  assert.notEqual(i, -1, `regra ausente: ${selector}`);
  return source.slice(i, source.indexOf('}', i));
}

test('BUG-258: em tela de toque os campos de texto têm pelo menos 16px (sem zoom automático do iOS)', () => {
  const g = css('globals.css');
  const block = g.match(/@media \(hover: none\) and \(pointer: coarse\) \{\s*html :is\(input[^{]*\{([^}]*)\}/);
  assert.ok(block, 'bloco de toque para campos de texto ausente em globals.css');
  assert.match(block[1], /font-size:\s*16px/);
  assert.match(block[0], /select/);
  assert.match(block[0], /textarea/);
  assert.match(block[0], /\[type='checkbox'\]/, 'checkbox não deve ser afetado');
});

test('BUG-258: alturas de tela usam a área visível (dvh) com 100vh só como reserva', () => {
  const g = css('globals.css');
  for (const sel of ['body', '.shell', '.sidebar', '.modal']) {
    const r = rule(g, sel);
    if (/100vh/.test(r)) assert.match(r, /100dvh/, `${sel} usa 100vh sem 100dvh`);
  }
  const toc = rule(css('public.css'), '.legal-toc');
  assert.match(toc, /100dvh/, '.legal-toc usa 100vh sem 100dvh');
});
