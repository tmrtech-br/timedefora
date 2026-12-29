const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

function readFrontend(...segments) {
  return fs.readFileSync(path.join(__dirname, '..', ...segments), 'utf8');
}

test('PR 854 residual (MEDIA): area rolavel de ConsoleNow tem foco por teclado, role region e nome acessivel', () => {
  const tsx = readFrontend('src', 'components', 'admin', 'ConsoleNow.tsx');
  const css = readFrontend('src', 'components', 'admin', 'ConsoleNow.module.css');

  const scrollDivMatch = tsx.match(/<div[^>]*data-testid="card-scroll"[^>]*>/s);
  assert.ok(scrollDivMatch, 'div data-testid="card-scroll" deve existir');
  const attrs = scrollDivMatch[0];
  assert.match(attrs, /\btabIndex=\{0\}/, 'area rolavel deve ter tabIndex={0}');
  assert.match(attrs, /\brole="region"/, 'area rolavel deve ter role="region"');
  assert.match(attrs, /\baria-label=\{`Detalhes de \$\{card\.name\}`\}/, 'area rolavel deve ter aria-label com o nome do console');

  assert.match(css, /\.body:focus-visible\s*\{[^}]*outline:/, '.body:focus-visible deve ter foco visivel');
});

test('PR 854 residual (BAIXAS seguras): sinal de falha em aberto no topo e esmaecimento no rodape rolavel', () => {
  const tsx = readFrontend('src', 'components', 'admin', 'ConsoleNow.tsx');
  const css = readFrontend('src', 'components', 'admin', 'ConsoleNow.module.css');

  assert.match(tsx, /card\.failure\?\.open\s*&&\s*<span[^>]*styles\.openAlert[^>]*>.*Falha em aberto<\/span>/);
  assert.match(css, /\.openAlert\s*\{[^}]*color:\s*var\(--red\)/);
  assert.match(css, /\.openAlert\s*\{[^}]*white-space:\s*nowrap/);

  assert.match(tsx, /<span[^>]*styles\.scrollFade[^>]*aria-hidden="true"/);
  assert.match(css, /\.scrollFade\s*\{[^}]*position:\s*sticky[^}]*pointer-events:\s*none/s);
});
