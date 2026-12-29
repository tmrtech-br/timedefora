const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

async function loadHelper() {
  return import('../src/lib/streamerPortal.mjs');
}

test('S3: perfis, menus do portal e entrada única na barra lateral seguem decisão do dono', async () => {
  const { resolvePortalProfile, portalMenuItems, sidebarPortalEntry } = await loadHelper();

  assert.equal(resolvePortalProfile({ roles: ['client'], isStreamer: true }), 'streamer');
  assert.equal(resolvePortalProfile({ roles: ['client', 'owner'], isStreamer: false }), 'owner');
  assert.equal(resolvePortalProfile({ roles: ['client', 'owner'], isStreamer: true }), 'dual');
  assert.equal(resolvePortalProfile({ roles: ['admin'], isStreamer: true, staff: true }), 'staff');
  assert.equal(resolvePortalProfile({ roles: ['superadmin'], staff: true, superadmin: true }), 'owner');
  assert.equal(resolvePortalProfile({ roles: ['client'], isStreamer: false }), 'none');

  assert.deepEqual(
    portalMenuItems('streamer').map((m) => m.label),
    ['Resumo cupons', 'Configurações bancárias', 'Suporte'],
  );
  assert.deepEqual(
    portalMenuItems('owner').map((m) => m.label),
    ['Resumo aluguel', 'Cadastro', 'Configurações bancárias', 'Suporte', 'Ajuda'],
  );
  assert.deepEqual(
    portalMenuItems('dual').map((m) => m.label),
    ['Resumo', 'Cadastro', 'Configurações bancárias', 'Suporte', 'Ajuda'],
  );

  assert.deepEqual(
    sidebarPortalEntry({ roles: ['client'], isStreamer: true }),
    { href: '/streamer', label: 'Portal do streamer', kind: 'streamer' },
  );
  assert.deepEqual(
    sidebarPortalEntry({ roles: ['client', 'owner'], isStreamer: false }),
    { href: '/proprietario', label: 'Portal do proprietário', kind: 'owner' },
  );
  assert.deepEqual(
    sidebarPortalEntry({ roles: ['client', 'owner'], isStreamer: true }),
    { href: '/proprietario', label: 'Meu portal', kind: 'dual', also: ['/streamer'] },
  );
  assert.deepEqual(
    sidebarPortalEntry({ roles: ['client'], isStreamer: false }),
    { href: '/alugue-seu-console', label: 'Alugue seu console', kind: 'cta' },
  );
  assert.equal(sidebarPortalEntry({ roles: ['admin'], isStreamer: true, staff: true }), null);
});

test('S4: real, teste e indefinida nunca são somados em séries, gráficos ou PDF', async () => {
  const {
    availableOrigins,
    pickDefaultOrigin,
    buildDailySeries,
    groupByStatus,
    groupByGame,
    buildStreamerPdfTables,
  } = await loadHelper();

  const summary = {
    totais: {
      real: { disponivel_centavos: 1500, aguardando_7_dias_centavos: 0, aguardando_24_horas_centavos: 300, retido_centavos: 200, enviado_centavos: 5000 },
      teste: { disponivel_centavos: 9900, aguardando_7_dias_centavos: 1200, aguardando_24_horas_centavos: 0, retido_centavos: 800, enviado_centavos: 4400 },
      indefinida: { disponivel_centavos: 0, aguardando_7_dias_centavos: 0, aguardando_24_horas_centavos: 0, retido_centavos: 0, enviado_centavos: 0 },
    },
    cupom: { code: 'LIVEMARIA', commission_bps: 1000, usos: { real: 5, teste: 12, indefinida: 0 } },
    por_dia: [
      { origem: 'real', dia: '2026-12-28', quantidade: 2, centavos: 600 },
      { origem: 'teste', dia: '2026-12-28', quantidade: 4, centavos: 1900 },
    ],
    por_mes: [],
    por_jogo: [
      { origem: 'real', jogo: 'GTA V', quantidade: 2, centavos: 600 },
      { origem: 'teste', jogo: 'GTA V', quantidade: 4, centavos: 1900 },
    ],
    por_situacao: [
      { origem: 'real', situacao: 'liberada', quantidade: 2, centavos: 600 },
      { origem: 'teste', situacao: 'retida', quantidade: 4, centavos: 1900 },
    ],
  };

  assert.deepEqual(availableOrigins(summary), ['real', 'teste']);
  assert.equal(pickDefaultOrigin(summary, null), 'real');
  assert.equal(pickDefaultOrigin(summary, 'teste'), 'teste');

  const realDaily = buildDailySeries(summary.por_dia, 'real', '2026-12-28', '2026-12-29');
  assert.deepEqual(realDaily, [
    { day: '2026-12-28', quantidade: 2, centavos: 600 },
    { day: '2026-12-29', quantidade: 0, centavos: 0 },
  ]);
  const testGames = groupByGame(summary.por_jogo, 'teste');
  assert.deepEqual(testGames, [{ label: 'GTA V', value: 1900, quantidade: 4 }]);
  assert.deepEqual(groupByStatus(summary.por_situacao, 'real').map((x) => [x.key, x.value]), [['liberada', 2]]);

  const pdfTables = buildStreamerPdfTables(summary, [], [], (v) => String(v ?? ''));
  assert.equal(pdfTables[0].title, 'Resumo (Real)');
  assert.equal(pdfTables[1].title, 'Resumo (Teste)');
  // Real disponível é R$ 15,00; Teste disponível é R$ 99,00; nunca R$ 114,00.
  assert.match(String(pdfTables[0].rows[0][1]), /15,00/);
  assert.match(String(pdfTables[1].rows[0][1]), /99,00/);
});

test('S4: aviso de Stripe retido, filtros de período e abatimento compartilhado no perfil duplo', async () => {
  const {
    hasAnyHeldForStripeWarning,
    resolvePeriodDates,
    payoutOffsetDisplay,
    formatCommissionPercent,
  } = await loadHelper();

  const summaryHeld = {
    totais: {
      real: { disponivel_centavos: 0, aguardando_7_dias_centavos: 0, aguardando_24_horas_centavos: 0, retido_centavos: 0, enviado_centavos: 0 },
      teste: { disponivel_centavos: 0, aguardando_7_dias_centavos: 0, aguardando_24_horas_centavos: 0, retido_centavos: 750, enviado_centavos: 0 },
      indefinida: { disponivel_centavos: 0, aguardando_7_dias_centavos: 0, aguardando_24_horas_centavos: 0, retido_centavos: 0, enviado_centavos: 0 },
    },
  };
  assert.equal(hasAnyHeldForStripeWarning(summaryHeld, { enabled: true, status: 'pending' }), true);
  assert.equal(hasAnyHeldForStripeWarning(summaryHeld, { enabled: true, status: 'restricted' }), true);
  assert.equal(hasAnyHeldForStripeWarning(summaryHeld, { enabled: true, status: 'active' }), false);
  assert.equal(hasAnyHeldForStripeWarning(summaryHeld, { enabled: false, status: null }), false);

  const ref = new Date('2026-12-29T15:00:00Z');
  assert.deepEqual(resolvePeriodDates('30d', ref), { de: '2026-11-30', ate: '2026-12-29' });
  assert.deepEqual(resolvePeriodDates('this_month', ref), { de: '2026-12-01', ate: '2026-12-29' });
  assert.deepEqual(resolvePeriodDates('last_month', ref), { de: '2026-11-01', ate: '2026-11-30' });
  assert.deepEqual(resolvePeriodDates('all', ref), { de: '', ate: '' });
  assert.deepEqual(resolvePeriodDates('custom', ref, '2026-12-10', '2026-12-20'), { de: '2026-12-10', ate: '2026-12-20' });

  // Perfil duplo: enviado mantém bruto de cupons (R$ 30,00), abatimento é rotulado como compartilhado.
  const dualRow = payoutOffsetDisplay({
    enviado_centavos: 3000,
    abatido_centavos: 1200,
    liquido_transferencia_centavos: 5800,
    abatimento_compartilhado: true,
  });
  assert.match(dualRow.sentLabel, /30,00/);
  assert.equal(dualRow.sentNote, 'Bruto de cupons');
  assert.match(dualRow.offsetLabel, /12,00/);
  assert.equal(dualRow.sharedLabel, 'Abatido no lote (aluguel e cupons juntos)');
  assert.match(dualRow.netLabel, /58,00/);

  const soloRow = payoutOffsetDisplay({
    enviado_centavos: 1800,
    abatido_centavos: 500,
    liquido_transferencia_centavos: 1800,
    abatimento_compartilhado: false,
  });
  assert.match(soloRow.sentLabel, /18,00/);
  assert.equal(soloRow.sentNote, null);
  assert.equal(soloRow.sharedLabel, null);

  assert.equal(formatCommissionPercent(1000), '10%');
  assert.equal(formatCommissionPercent(1250), '12,5%');
});

test('S3: isolamento do portal do streamer puro e movimentação de Meus repasses', () => {
  const root = path.resolve(__dirname, '..');
  const streamerPortalSrc = fs.readFileSync(path.join(root, 'src/components/streamer/StreamerPortal.tsx'), 'utf8');
  const ownerDashSrc = fs.readFileSync(path.join(root, 'src/components/owner/OwnerDashboard.tsx'), 'utf8');
  const stripeSrc = fs.readFileSync(path.join(root, 'src/components/StripeOnboarding.tsx'), 'utf8');

  assert.doesNotMatch(streamerPortalSrc, /\/owner\/consoles|\/owner\/psn-accounts|OwnerConsoles|OwnerHelp/);
  assert.match(streamerPortalSrc, /defaultSubject="Portal do streamer"/);
  assert.match(ownerDashSrc, /<MyPayouts title="Meus repasses do aluguel"/);
  assert.doesNotMatch(stripeSrc, /<MyPayouts/);
  assert.match(stripeSrc, /Seus repasses ficam no fim do/);
});
