const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const read = (rel) => fs.readFileSync(path.join(__dirname, '..', rel), 'utf8');

test('termos de proprietário e streamer compartilham o mesmo contêiner centralizado e mais largo', () => {
  const css = read('src/app/public.css');
  const enrollRule = css.match(/^\.enroll \{[^}]+\}/m)?.[0] ?? '';
  const shellRule = css.match(/^\.terms-shell,\s*\r?\n\.streamer-terms \{[^}]+\}/m)?.[0] ?? '';
  const centerRule = css.match(/^\.redeem-shell, \.terms-shell, \.streamer-terms \{[^}]+\}/m)?.[0] ?? '';

  assert.match(enrollRule, /margin-inline: auto/);
  assert.match(centerRule, /margin-inline: auto/);
  assert.match(centerRule, /width: 100%/);

  const enrollWidth = Number(enrollRule.match(/max-width: (\d+)px/)?.[1]);
  const shellWidth = Number(shellRule.match(/max-width: (\d+)px/)?.[1]);
  assert.ok(enrollWidth > 600, `esperava largura > 600px, obteve ${enrollWidth}`);
  assert.equal(enrollWidth, shellWidth);
});

test('telas de termos do proprietário e do streamer reutilizam as mesmas classes de layout', () => {
  const ownerTermsPage = read('src/app/proprietario/termos/page.tsx');
  const ownerPage = read('src/app/proprietario/page.tsx');
  const streamerPage = read('src/app/streamer/page.tsx');
  const ownerEnrollment = read('src/components/owner/OwnerEnrollment.tsx');

  for (const [name, source] of [
    ['proprietario/termos', ownerTermsPage],
    ['proprietario', ownerPage],
    ['streamer', streamerPage],
  ]) {
    assert.match(source, /terms-shell/, `${name} deve usar terms-shell`);
  }

  for (const cls of ['enroll-hero', 'enroll-bar', 'enroll-intro', 'enroll-list', 'enroll-confirm']) {
    assert.match(ownerEnrollment, new RegExp(cls), `OwnerEnrollment deve usar ${cls}`);
    assert.match(streamerPage, new RegExp(cls), `TermsForm de streamer deve usar ${cls}`);
  }
});
