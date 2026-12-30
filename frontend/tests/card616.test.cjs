const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const read = p => fs.readFileSync(path.join(__dirname, '..', p), 'utf8');
test('termos mantêm largura de leitura e não exibem aviso agendado ao streamer', () => {
  const css = read('src/app/public.css');
  const page = read('src/app/streamer/page.tsx');
  assert.match(css, /\.enroll\s*\{[^}]*max-width:\s*68ch/);
  assert.match(css, /\.enroll-list\s*\{[^}]*gap:\s*8px/);
  assert.match(page, /className="enroll-intro"/);
  assert.doesNotMatch(page, /UpcomingTerms|upcoming_terms/);
});
