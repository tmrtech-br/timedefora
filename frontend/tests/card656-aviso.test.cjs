const test = require('node:test');
const assert = require('node:assert/strict');

const load = () => import('../src/lib/retainedNotice.mjs');
const deadline = (dias, garantido_ate, valor_centavos) => ({ dias, garantido_ate, valor_centavos });
const base = {
  hoje: '2027-02-01T12:00:00Z', totais: { credito: 5000, analise: 0, liberado: 0 }, falta_pix: true,
  vencido_centavos: 0, proximo_repasse: '2027-02-08T13:00:00Z',
};
const all = (n) => `${n.title} ${n.text}`.replace(/\s+/g, ' ');

test('Card 656: depois de 12 meses, só o valor vencido aparece como vencido', async () => {
  const { retainedNotice } = await load();
  for (const short of [true, false]) {
    const notice = retainedNotice({ ...base, situacao: 'apos', vencido_centavos: 1200,
      mais_antigo: deadline(400, '2026-12-20T12:00:00Z', 1200), vencendo: deadline(30, '2028-01-02T12:00:00Z', 3800) }, short);
    assert.match(notice.title, /12,00 terminou/);
    assert.doesNotMatch(notice.title, /50,00/);
    assert.match(notice.text.replace(/\s+/g, ' '), /outros R\$ 38,00 seguem no prazo garantido.*02\/01\/2028/);
  }
});

test('Card 656: o fim do prazo usa o valor que ainda está no prazo', async () => {
  const { retainedNotice } = await load();
  const notice = retainedNotice({ ...base, situacao: 'd335', vencido_centavos: 1200,
    mais_antigo: deadline(400, '2026-12-20T12:00:00Z', 1200), vencendo: deadline(345, '2027-02-21T12:00:00Z', 900) }, false);
  assert.match(all(notice), /Faltam 20 dias do prazo garantido para R\$ 9,00/);
  assert.match(all(notice), /R\$ 12,00 já passaram dos 12 meses/);
  assert.doesNotMatch(all(notice), /20\/12\/2026/);
});

test('Card 656: quando só falta o Stripe, o texto não pede chave Pix', async () => {
  const { retainedNotice } = await load();
  for (const situacao of ['valor', 'd30', 'd180']) {
    const notice = retainedNotice({ ...base, situacao, falta_pix: false,
      mais_antigo: deadline(40, '2027-12-20T12:00:00Z', 1200), vencendo: deadline(40, '2027-12-20T12:00:00Z', 1200) }, false);
    assert.doesNotMatch(all(notice), /Pix/);
    assert.match(all(notice), /Stripe/);
  }
});
