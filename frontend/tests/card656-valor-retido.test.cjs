const test = require('node:test');
const assert = require('node:assert/strict');

test('Card 656: sem o recurso na API, o menu não tem "Valor retido"', async () => {
  const { isRetainedData, portalMenuItems, visibleMenuItems } = await import('../src/lib/streamerPortal.mjs');

  for (const answer of [null, undefined, {}, { error: 'Not Found' }, { itens: [] }]) assert.equal(isRetainedData(answer), false);
  assert.equal(isRetainedData({ totais: { credito: 0, analise: 0, liberado: 0 }, itens: [] }), true);

  for (const profile of ['streamer', 'owner', 'dual']) {
    const items = portalMenuItems(profile);
    assert.ok(!visibleMenuItems(items, false).some((m) => m.id === 'retido'), profile);
    assert.equal(visibleMenuItems(items, false).length, items.length - 1, profile);
    assert.deepEqual(visibleMenuItems(items, true), items, profile);
  }
});
