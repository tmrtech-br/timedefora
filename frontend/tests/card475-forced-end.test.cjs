const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const page = fs.readFileSync(path.join(__dirname, '..', 'src/app/jogar/[sessionId]/page.tsx'), 'utf8');

test('card 475: o convite de girar o aparelho não cobre o aviso de encerramento', () => {
  assert.match(page, /<RotateHint active=\{!ended && forcedLeft === null\} \/>/);
});

test('card 475: o aviso aparece na página e também dentro do player (tela cheia)', () => {
  assert.equal(page.match(/<ForcedEndBanner /g).length, 2);
});
