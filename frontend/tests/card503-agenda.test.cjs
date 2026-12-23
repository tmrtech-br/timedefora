// Card 503 (O9): o calendário do proprietário usa a mesma rolagem até "agora" do painel (coberta no e2e A23).
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

test('O9: calendário do proprietário marca "agora" e abre rolado nele', () => {
  const src = fs.readFileSync(path.join(__dirname, '..', 'src/components/owner/OwnerHours.tsx'), 'utf8');
  assert.match(src, /useScrollToNow\(day, true\)/);
  assert.match(src, /className="cal2 owner-calendar" ref=\{calendar\}/);
  assert.match(src, /className="cal2-now"/);
});
