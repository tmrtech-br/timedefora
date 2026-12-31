const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const src = fs.readFileSync(path.join(__dirname, '..', 'src/components/admin/Params.tsx'), 'utf8');
const start = src.indexOf('<input key={String(v.streamer_terms_notice_days)}');
const field = src.slice(start, src.indexOf('</label>', start));

test('Card 652: campo do aviso dos Termos do Streamer aceita somente de 30 a 90 dias', () => {
  assert.ok(start > 0);
  assert.match(field, /min=\{30\} max=\{90\}/);
  assert.match(src, /30 a 90; padrão 30/);
  const body = field.match(/onBlur=\{\(e\) => \{([\s\S]*)\}\} \/>/)[1];
  const blur = new Function('e', 'v', 'ask', 'setNoticeError', body);
  for (const [typed, ok] of [['', false], ['1', false], ['29', false], ['45.5', false], ['91', false], ['30', false], ['31', true], ['90', true]]) {
    const e = { target: { value: typed } };
    const asked = [];
    const errors = [];
    // O valor salvo é 30: digitar 30 não pede confirmação nem mostra erro.
    blur(e, { streamer_terms_notice_days: 30 }, (_key, value) => asked.push(value), (msg) => errors.push(msg));
    assert.deepEqual(asked, ok ? [Number(typed)] : [], `confirmação para "${typed}"`);
    const invalid = !ok && typed !== '30';
    assert.deepEqual(errors, invalid ? ['Informe de 30 a 90 dias.'] : [], `erro para "${typed}"`);
    if (invalid) assert.equal(e.target.value, '30');
  }
});
