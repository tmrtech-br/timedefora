// BUG #258: no iPhone 13 a página ficava maior que a área visível.
// Causas: (1) campos de texto com 14px fazem o Safari do iOS dar zoom ao focar (abaixo de 16px) e a
// página não volta ao tamanho; (2) alturas em 100vh no iOS valem a tela sem a barra do Safari.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const css = (name) => fs.readFileSync(path.join(__dirname, '..', 'src', 'app', name), 'utf8');

function rule(source, selector) {
  // Só a regra que começa a linha com o seletor: "html, body {" não pode passar por "body {".
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const match = new RegExp(`^${escaped} \\{`, 'm').exec(source);
  assert.ok(match, `regra ausente: ${selector}`);
  const i = match.index;
  return source.slice(i, source.indexOf('}', i));
}

// A declaração com 100vh vem antes: navegador sem dvh fica com ela; com dvh, a segunda vence.
function assertFallbackOrder(declarations, sel) {
  const vh = declarations.indexOf('100vh');
  const dvh = declarations.indexOf('100dvh');
  assert.notEqual(vh, -1, `${sel} sem 100vh de reserva`);
  assert.notEqual(dvh, -1, `${sel} usa 100vh sem 100dvh`);
  assert.ok(vh < dvh, `${sel}: 100dvh precisa vir depois de 100vh, senão a reserva anula o dvh`);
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
    if (/100vh/.test(r)) assertFallbackOrder(r, sel);
  }
  assertFallbackOrder(rule(css('public.css'), '.legal-toc'), '.legal-toc');
});
